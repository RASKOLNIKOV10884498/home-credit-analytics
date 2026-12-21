"""Post-load reconciliation: prove the ledger, the staged rows and the source agree.

A load is not successful because COPY returned. This module reads the durable counts back
from the database and compares them with the source expectation and the in-process counts,
then checks lineage continuity, duplicates, rejection/exclusion counts, completion
evidence, run status and the reporting activation gate.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from . import source_contracts as sc

# Approved R1 defaults: zero source rejects and zero source exclusions. Any nonzero
# policy needs a reviewed contract, so a nonzero durable count is a discrepancy here.
ZERO_REJECTS = 0
ZERO_EXCLUSIONS = 0


@dataclass
class FileReconciliation:
    file_name: str
    source_file_id: int
    table: str
    expected_records: Optional[int]
    processed_records: Optional[int]
    observed_records: int = -1
    logical_records: int = -1
    accepted_records: int = -1
    rejected_records: int = -1
    excluded_records: int = -1
    flagged_records: int = -1
    staged_records: int = -1
    distinct_ordinals: int = -1
    min_ordinal: int = -1
    max_ordinal: int = -1
    file_started_events: int = -1
    file_completed_events: int = -1
    validation_state: str = "-"
    source_sha256: str = "-"
    problems: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems

    def as_dict(self) -> dict:
        result = {name: getattr(self, name) for name in (
            "file_name", "source_file_id", "table", "expected_records",
            "processed_records", "observed_records", "logical_records",
            "accepted_records", "rejected_records", "excluded_records",
            "flagged_records", "staged_records", "distinct_ordinals",
            "min_ordinal", "max_ordinal", "file_started_events",
            "file_completed_events", "validation_state", "source_sha256")}
        result["ok"] = self.ok
        result["problems"] = list(self.problems)
        return result


@dataclass
class RunReconciliation:
    load_run_id: int
    files: List[FileReconciliation] = field(default_factory=list)
    load_status: str = "-"
    active_for_reporting: str = "-"
    event_count: int = -1
    finished_at: str = "-"
    problems: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems and all(entry.ok for entry in self.files)

    def as_dict(self) -> dict:
        return {"load_run_id": self.load_run_id,
                "load_status": self.load_status,
                "active_for_reporting": self.active_for_reporting,
                "event_count": self.event_count,
                "finished_at": self.finished_at,
                "files": [entry.as_dict() for entry in self.files],
                "ok": self.ok, "problems": list(self.problems)}


class ReconciliationError(Exception):
    """The durable state does not support a completed-load claim."""


_FILE_SQL = (
    "SELECT coalesce(f.observed_record_count::text,'-1')||'|'||"
    "coalesce(f.logical_row_count::text,'-1')||'|'||"
    "coalesce(f.accepted_row_count::text,'-1')||'|'||"
    "coalesce(f.rejected_row_count::text,'-1')||'|'||"
    "coalesce(f.excluded_row_count::text,'-1')||'|'||"
    "coalesce(f.flagged_row_count::text,'-1')||'|'||"
    "coalesce(f.validation_state,'-')||'|'||"
    "coalesce(f.source_sha256,'-')||'|'||"
    "(SELECT count(*)::text FROM {table} t WHERE t.source_file_id={sfid} AND t.load_run_id={run})||'|'||"
    "(SELECT count(DISTINCT t.source_row_number)::text FROM {table} t WHERE t.source_file_id={sfid} AND t.load_run_id={run})||'|'||"
    "(SELECT coalesce(min(t.source_row_number),0)::text FROM {table} t WHERE t.source_file_id={sfid} AND t.load_run_id={run})||'|'||"
    "(SELECT coalesce(max(t.source_row_number),0)::text FROM {table} t WHERE t.source_file_id={sfid} AND t.load_run_id={run})||'|'||"
    "(SELECT count(*)::text FROM audit.load_event e WHERE e.source_file_id={sfid} AND e.event_type='file_started'{attempt})||'|'||"
    "(SELECT count(*)::text FROM audit.load_event e WHERE e.source_file_id={sfid} AND e.event_type='file_completed'{attempt})"
    " FROM audit.source_file f WHERE f.source_file_id={sfid} AND f.load_run_id={run}"
)

_RUN_SQL = ("SELECT load_status||'|'||active_for_reporting::text||'|'||event_count::text"
            "||'|'||coalesce(finished_at::text,'-') FROM audit.load_run"
            " WHERE load_run_id=%d")


class Reconciler(object):
    """Read-only reconciliation against the same database the loader used."""

    def __init__(self, database):
        self._db = database

    def reconcile_file(self, run_id: int, role: sc.SourceRole, source_file_id: int,
                       expected_records: Optional[int] = None,
                       processed_records: Optional[int] = None,
                       attempt_id: Optional[str] = None) -> FileReconciliation:
        # Evidence is per attempt: a retried file legitimately starts once in each attempt,
        # so counting across the whole run would misread a retry as a duplicate start.
        attempt_clause = ""
        if attempt_id:
            attempt_clause = " AND e.attempt_id = '%s'::uuid" % attempt_id
        sql = _FILE_SQL.format(table=role.table, sfid=int(source_file_id), run=int(run_id),
                               attempt=attempt_clause)
        row = self._db.query(sql).strip()
        if not row:
            raise ReconciliationError("SOURCE_FILE_REGISTRATION_MISSING %s" % role.filename)
        parts = row.split("|")
        if len(parts) != 14:
            raise ReconciliationError("RECONCILIATION_RESULT_MALFORMED %s" % role.filename)
        numbers = [int(value) for value in parts[:6]]
        entry = FileReconciliation(
            file_name=role.filename, source_file_id=int(source_file_id), table=role.table,
            expected_records=expected_records, processed_records=processed_records,
            observed_records=numbers[0], logical_records=numbers[1],
            accepted_records=numbers[2], rejected_records=numbers[3],
            excluded_records=numbers[4], flagged_records=numbers[5],
            validation_state=parts[6], source_sha256=parts[7],
            staged_records=int(parts[8]), distinct_ordinals=int(parts[9]),
            min_ordinal=int(parts[10]), max_ordinal=int(parts[11]),
            file_started_events=int(parts[12]), file_completed_events=int(parts[13]))
        self._check_file(entry)
        return entry

    @staticmethod
    def _check_file(entry: FileReconciliation) -> None:
        problems = entry.problems
        staged = entry.staged_records

        def require(condition, message):
            if not condition:
                problems.append(message)

        require(staged >= 0, "STAGED_COUNT_MISSING")
        require(entry.logical_records == staged,
                "LOGICAL_MISMATCH logical=%d staged=%d" % (entry.logical_records, staged))
        require(entry.accepted_records == staged,
                "ACCEPTED_MISMATCH accepted=%d staged=%d" % (entry.accepted_records, staged))
        require(entry.rejected_records == ZERO_REJECTS,
                "UNEXPECTED_REJECTS %d" % entry.rejected_records)
        require(entry.excluded_records == ZERO_EXCLUSIONS,
                "UNEXPECTED_EXCLUSIONS %d" % entry.excluded_records)
        require(entry.flagged_records == ZERO_REJECTS,
                "UNEXPECTED_FLAGS %d" % entry.flagged_records)
        require(entry.processed_records is None or entry.processed_records == staged,
                "PROCESSED_MISMATCH processed=%s staged=%d" %
                (entry.processed_records, staged))
        require(entry.expected_records is None or entry.expected_records == staged,
                "EXPECTED_MISMATCH expected=%s staged=%d" %
                (entry.expected_records, staged))
        require(entry.observed_records in (-1, staged),
                "OBSERVED_MISMATCH observed=%d staged=%d" %
                (entry.observed_records, staged))
        require(entry.distinct_ordinals == staged,
                "DUPLICATE_LINEAGE distinct=%d staged=%d" %
                (entry.distinct_ordinals, staged))
        require(entry.min_ordinal == (1 if staged else 0),
                "LINEAGE_GAP_AT_START min=%d" % entry.min_ordinal)
        require(entry.max_ordinal == staged,
                "LINEAGE_GAP_AT_END max=%d staged=%d" % (entry.max_ordinal, staged))
        require(entry.file_started_events >= 1,
                "FILE_STARTED_EVIDENCE %d" % entry.file_started_events)
        require(entry.file_completed_events >= 1,
                "FILE_COMPLETED_EVIDENCE %d" % entry.file_completed_events)
        require(entry.validation_state == "loaded",
                "FILE_NOT_LOADED %s" % entry.validation_state)
        require(entry.source_sha256 not in ("-", ""),
                "SOURCE_FINGERPRINT_MISSING")

    def reconcile_run(self, run_id: int,
                      files: Sequence[Tuple[sc.SourceRole, int, Optional[int], Optional[int]]],
                      expected_file_names: Sequence[str] = (),
                      require_validated: bool = True,
                      attempt_id: Optional[str] = None) -> RunReconciliation:
        """Reconcile one run.

        ``require_validated`` is True for a post-hoc audit of a finished run. The loader
        passes False while gating completion: the run is still ``loading`` at that moment
        because this reconciliation is precisely what authorises the ``validated``
        transition, so demanding ``validated`` up front would be circular.
        """
        row = self._db.query(_RUN_SQL % int(run_id)).strip()
        if not row:
            raise ReconciliationError("LOAD_RUN_MISSING %d" % run_id)
        parts = row.split("|")
        if len(parts) != 4:
            raise ReconciliationError("LOAD_RUN_RESULT_MALFORMED")
        result = RunReconciliation(load_run_id=int(run_id), load_status=parts[0],
                                   active_for_reporting=parts[1],
                                   event_count=int(parts[2]), finished_at=parts[3])
        for role, source_file_id, expected, processed in files:
            result.files.append(self.reconcile_file(
                run_id, role, source_file_id, expected_records=expected,
                processed_records=processed, attempt_id=attempt_id))
        if expected_file_names:
            present = [entry.file_name for entry in result.files]
            missing = [name for name in expected_file_names if name not in present]
            if missing:
                result.problems.append("MISSING_FILES %s" % ",".join(missing))
        if require_validated and result.load_status != "validated":
            result.problems.append("RUN_NOT_VALIDATED %s" % result.load_status)
        if not require_validated and result.load_status in ("failed", "aborted"):
            result.problems.append("RUN_BLOCKED %s" % result.load_status)
        if result.active_for_reporting not in ("false", "f"):
            result.problems.append("REPORTING_ACTIVATED %s" % result.active_for_reporting)
        if result.event_count <= 0:
            result.problems.append("NO_AUDIT_EVENTS")
        return result

    def assert_complete(self, result: RunReconciliation) -> None:
        """Gate the completed-load claim. Raises instead of declaring a false success."""
        if not result.ok:
            raise ReconciliationError("RECONCILIATION_FAILED " + "; ".join(
                result.problems + [p for entry in result.files for p in entry.problems]))
