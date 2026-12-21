"""File-level ingestion: one attempt, four required files, one transaction per file.

The shape follows the approved rules and nothing else:

* the attempt is admitted once, before any source work, and a refusal writes nothing;
* each required file emits ``file_started`` once per attempt and is loaded in **one**
  transaction that also carries its ``file_completed`` event, so destination rows, final
  dispositions, loaded state, completion evidence and counts commit together;
* batches are a streaming and accounting boundary only -- never a commit point;
* a failed or cancelled file rolls the whole file back, and the outcome is reconciled from
  the ledger rather than assumed;
* an acknowledgement that cannot be established records ``attempt_uncertain`` and stops;
  the run is then status-blocked until a separately admitted control resolves it.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from . import application, audit, child_records, csv_reader, db as _db, limits, source_contracts as sc
from . import reconciliation as _recon
from . import recovery as _recovery
from . import sources as _sources

TABLE_COLUMNS = {
    "stg.application": ("load_run_id", "source_file_id", "source_row_number", "cohort"),
    "stg.previous_application": ("load_run_id", "source_file_id", "source_row_number"),
    "stg.bureau": ("load_run_id", "source_file_id", "source_row_number"),
}

_ESCAPES = (("\\", "\\\\"), ("\t", "\\t"), ("\n", "\\n"), ("\r", "\\r"))


class AlreadyIngested(Exception):
    """The same four-file fingerprint set has already completed a validated run."""


def copy_value(value) -> str:
    if value is None:
        return "\\N"
    if isinstance(value, bool):
        raise ValueError("booleans are not a source representation")
    text = str(value)
    for source, replacement in _ESCAPES:
        text = text.replace(source, replacement)
    return text


def staging_columns(role: sc.SourceRole) -> Tuple[str, ...]:
    prefix = TABLE_COLUMNS[role.table]
    source = tuple(role.target_column(c) for c in role.header)
    return tuple(prefix) + tuple(c for c in source if c not in prefix)


def copy_statement(role: sc.SourceRole) -> str:
    return "COPY %s (%s) FROM stdin WITH (FORMAT text);" % (
        role.table, ", ".join(staging_columns(role)))


def adapter_for(role: sc.SourceRole):
    if role.table == "stg.application":
        return application.adapt
    return child_records.adapt


@dataclass
class FileReport:
    role: str
    source_file_id: int
    rows: int = 0
    bytes_copied: int = 0
    batches: int = 0
    state: str = "registered"
    failure: Optional[str] = None
    closed: str = "open"


@dataclass
class RunReport:
    load_run_id: int
    attempt_id: str
    files: List[FileReport] = field(default_factory=list)
    events: List[str] = field(default_factory=list)
    closed: str = "open"
    totals: Dict[str, int] = field(default_factory=dict)


class ResourceProbe(object):
    """Measure the approved resource limits at ingestion boundaries.

    Free disk, literal free host RAM and the server's own ``max_wal_size`` are measured
    once per file (and again between files, as the approved admission rule requires);
    batch boundaries reuse that measurement and add only in-process counters. Every
    number used to decide a stop lives in ``limits.py`` -- none is defined here.
    """

    WAL_SETTINGS_SQL = ("SELECT current_setting('max_wal_size') || '|' || "
                        "current_setting('checkpoint_timeout')")

    def __init__(self, database, path="."):
        self._db = database
        self._path = path
        self._disk = 0
        self._ram = 0
        self._wal = 0

    def check_admission(self, path=None):
        """Refuse before any run identity, admission or source read is created."""
        if path is not None:
            self._path = path
        self._disk = limits.free_disk_bytes(self._path)
        self._ram = limits.free_host_memory_bytes()
        row = self._db.query(self.WAL_SETTINGS_SQL).strip()
        self._wal = limits.parse_pg_size(row.split("|")[0])
        self._check(0.0, 0, 0)

    def check_file(self):
        # Re-check between files: the approved disk/RAM floors are admission limits.
        self.check_admission()

    def check_batch(self, transaction_seconds, batch_records, batch_bytes):
        self._check(transaction_seconds, batch_records, batch_bytes)

    def _check(self, seconds, records, accounted_bytes):
        # The PostgreSQL data volume lives on the same host filesystem as the worker,
        # so the same measured free space is the honest figure for both disk domains.
        limits.check_resources(limits.ResourceObservation(
            host_disk_bytes=self._disk, postgres_disk_bytes=self._disk,
            host_free_memory_bytes=self._ram,
            peak_worker_rss_bytes=limits.peak_rss_bytes(),
            wal_max_bytes=self._wal, transaction_seconds=seconds,
            batch_records=records, batch_accounted_bytes=accounted_bytes))


class FileLoader(object):
    def __init__(self, database, audit_client, batch_records=limits.BATCH_MAX_RECORDS,
                 batch_bytes=limits.BATCH_MAX_PAYLOAD_BYTES, resource_probe=None):
        self._db = database
        self._audit = audit_client
        self.batch_records = batch_records
        self.batch_bytes = batch_bytes
        self._resources = resource_probe or ResourceProbe(database)

    # ---------------------------------------------------------------- the file transaction

    def begin_transaction(self):
        """Open one psql transaction with the approved head statements.

        Exposed so a rollback-only rehearsal can share a single transaction across all
        four files: the child tables reference ``stg.application``, so rolling each file
        back independently would discard the parents before the children are checked.
        """
        return self._db.begin(["SET statement_timeout = '%s'" % limits.STATEMENT_TIMEOUT,
                               "SET ROLE homecredit_loader"])

    def load_file(self, run_id, attempt_id, role, stream, sha256, file_bytes,
                  watch=None, observed_records=None, rehearsal=False,
                  transaction=None) -> FileReport:
        registration = self._audit.register_file(
            run_id, role, sha256=sha256, file_bytes=file_bytes,
            count_method="loader parsed logical records",
            observed_records=observed_records)
        source_file_id = registration["source_file_id"]
        report = FileReport(role=role.name, source_file_id=source_file_id)

        if registration["redelivered"] and registration["validation_state"] == "loaded":
            # Identical content already committed for this role: reconcile, do not reload.
            report.state = "loaded_already"
            return report

        # Admission floors are re-checked before this file's transaction opens. A breach
        # takes the same confirmed-failure path as any other refusal, so the attempt is
        # closed with its outcome rather than left open with an unrecorded stop.
        try:
            self._resources.check_file()
        except limits.LimitBreached as failure:
            report.state = "failed"
            report.failure = type(failure).__name__ + ":" + str(failure)
            self._record_failure(run_id, attempt_id, source_file_id, report)
            return report

        try:
            self._audit.event(run_id, attempt_id, "file_started",
                              source_file_id=source_file_id,
                              details={"file_name": role.filename})
        except audit.RuleViolation as error:
            if error.reason == "TERMINAL_ALREADY_RECORDED":
                raise
            # A second start for the same (attempt, file) is refused by the ledger's own
            # unique index, which is the file-restart rule: the recovery cycle's
            # recovery_detected is what records the restart.
            report.failure = error.reason

        columns = staging_columns(role)
        adapter = adapter_for(role)
        parsed = csv_reader.parse_records(stream, role, run_id, source_file_id, watch=watch)

        completion_event = audit.event_id_for("file_completed", attempt_id=attempt_id,
                                              source_file_id=source_file_id)
        tail = [
            # observed = the count actually parsed from this file, written in the same
            # transaction as the rows. It is never the real-dataset expectation: a synthetic
            # or partial file must reconcile against what it actually contains.
            "UPDATE audit.source_file SET observed_record_count = ("
            "SELECT count(*) FROM %s WHERE source_file_id = %d),"
            " logical_row_count = (SELECT count(*) FROM %s WHERE source_file_id = %d),"
            " accepted_row_count = (SELECT count(*) FROM %s WHERE source_file_id = %d),"
            " rejected_row_count = 0, excluded_row_count = 0, validation_state = 'loaded'"
            " WHERE source_file_id = %d;"
            % (role.table, source_file_id, role.table, source_file_id, role.table,
               source_file_id, source_file_id),
            "SELECT audit.record_event(%d, '%s'::uuid, '%s'::uuid, 'file_completed', %d, "
            "NULL, 'loaded', NULL, '{}'::jsonb, NULL);"
            % (run_id, attempt_id, completion_event, source_file_id),
        ]

        shared = transaction is not None
        if not shared:
            transaction = self.begin_transaction()
        try:
            transaction.write(copy_statement(role) + "\n")
            buffer: List[str] = []
            buffered_bytes = 0
            for raw in parsed:
                record = adapter(raw, role)
                typed = record.row()
                line = "\t".join(copy_value(typed[column]) for column in columns) + "\n"
                buffer.append(line)
                buffered_bytes += len(line.encode("utf-8"))
                report.rows += 1
                if len(buffer) >= self.batch_records or buffered_bytes >= self.batch_bytes:
                    transaction.check_budget(report.rows)
                    self._resources.check_batch(transaction.elapsed(), len(buffer),
                                                buffered_bytes)
                    transaction.write("".join(buffer))
                    report.batches += 1
                    report.bytes_copied += buffered_bytes
                    buffer, buffered_bytes = [], 0
            if buffer:
                transaction.check_budget(report.rows)
                self._resources.check_batch(transaction.elapsed(), len(buffer),
                                            buffered_bytes)
                transaction.write("".join(buffer))
                report.batches += 1
                report.bytes_copied += buffered_bytes
            transaction.write("\\.\n")
            # Prove the bytes actually consumed are the ones we registered, before the
            # transaction commits: a file changed mid-ingest rolls the whole file back.
            if isinstance(stream, _sources.VerifiedStream):
                stream.verify()
            if shared:
                # Rehearsal data path: only the COPY body is written into the shared
                # transaction. No tail UPDATE and no completion event are emitted, because
                # the whole transaction is rolled back and because a ledger write here would
                # lock audit.load_run and block the next file's file_started (which runs on
                # its own connection). Parsing, COPY typing and the parent/child foreign keys
                # are still exercised end to end before the single ROLLBACK discards them.
                pass
            elif rehearsal:
                transaction.finish(tail, rollback_only=True)
            else:
                transaction.finish(tail)
        except _db.UncertainCommit as failure:
            # UncertainCommit subclasses DatabaseError, so it must be tested first: a lost
            # acknowledgement is reconciled, never reported as a confirmed rollback.
            transaction.abort("UNCERTAIN")
            resolved = self._reconcile_completion(run_id, attempt_id, completion_event, report)
            if resolved:
                return report
            report.state = "uncertain"
            report.failure = str(failure)[:200]
            self._audit.mark_file(source_file_id, "uncertain")
            self._audit.event(run_id, attempt_id, "attempt_uncertain",
                              outcome="uncertain_commit",
                              details={"source_file_id": source_file_id})
            return report
        except (csv_reader.ParseFailure, _db.DatabaseError, limits.LimitBreached) as failure:
            reason = getattr(failure, "reason", None) or str(failure)
            transaction.abort(reason)
            report.state = "failed"
            report.failure = type(failure).__name__ + ":" + str(reason)[:200]
            # The file transaction rolled back, so its tail UPDATE never ran: the durable
            # source_file row is still 'registered' by construction. The failure outcome is
            # carried by attempt_failed/attempt_closed, not by rewriting the file state.
            self._record_failure(run_id, attempt_id, source_file_id, report)
            return report

        report.state = "rehearsed" if rehearsal else "loaded"
        return report

    # ---------------------------------------------------------------- failure and recovery

    def _record_failure(self, run_id, attempt_id, source_file_id, report) -> None:
        """Failure confirmed and rollback confirmed: F then C, inside the cycle allowance."""
        state = self._audit.attempt_state(attempt_id) or {}
        if state.get("status") != "open":
            return
        cycles_used = state.get("recovery_cycles_used", 0)
        try:
            self._audit.event(run_id, attempt_id, "attempt_failed", outcome="rolled_back",
                              reason=report.failure,
                              details={"source_file_id": source_file_id})
        except audit.RuleViolation as error:
            report.failure = "%s + %s" % (report.failure, error.reason)
            return
        try:
            self._audit.event(run_id, attempt_id, "attempt_closed", outcome="failed",
                              details={"cycles_used": cycles_used})
            report.closed = "closed"
        except audit.RuleViolation as error:
            report.failure = "%s + %s" % (report.failure, error.reason)

    def _reconcile_completion(self, run_id, attempt_id, completion_event, report) -> bool:
        """Ask the ledger what committed instead of reinserting blind."""
        committed = self._audit.reconcile_event(completion_event)
        if committed and committed["event_type"] == "file_completed":
            report.state = "loaded"
            report.failure = "reconciled_after_lost_acknowledgement"
            return True
        return False


class IngestionRun(object):
    """One complete-release attempt over the four required inputs."""

    def __init__(self, database, dataset_label, purpose="complete", audit_client=None,
                 resource_probe=None):
        self._db = database
        self._audit = audit_client or audit.AuditClient(database)
        self._resources = resource_probe or ResourceProbe(database)
        self._loader = FileLoader(database, self._audit, resource_probe=self._resources)
        self._label = dataset_label
        self._purpose = purpose

    def fingerprint(self, path: str) -> Tuple[str, int]:
        """Streaming SHA-256 and byte count of one source file. Requires read permission."""
        digest = hashlib.sha256()
        total = 0
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
                total += len(chunk)
        return digest.hexdigest(), total

    def run(self, paths: Dict[str, str], watch: Optional[csv_reader.ResourceWatch] = None):
        """Own the project loader before any run identity or source work exists.

        The advisory lock is held by a dedicated session for the whole run, so two
        independent runs cannot interleave run/file state or audit event ordering.
        ``with`` releases it on success, on a refused admission and on any exception;
        a disconnected or killed holder is released by PostgreSQL itself.
        """
        with self._db.acquire_project_lock():
            return self._ingest(paths, watch, purpose="complete", rehearse=False)

    def rehearse(self, paths: Dict[str, str], watch: Optional[csv_reader.ResourceWatch] = None):
        """Transaction-controlled rollback-only rehearsal.

        The same discovery, admission and streaming COPY path runs as ``run``, but all four
        files share **one** transaction (the children reference ``stg.application``, so
        per-file rollback would discard the parents first) and that transaction ends in
        ``ROLLBACK``. Staging rows and the per-file completion events are therefore never
        persisted, the run is never marked ``validated`` and reporting is never activated.

        The ledger deliberately *does* persist: the run identity, its ``rehearsal``
        admission, the four ``source_file`` registrations and the
        ``attempt_admitted``/``file_started``/``attempt_closed(outcome='rehearsed')``
        events commit on their own connections. That is what makes the rehearsal auditable
        and what keeps the same manifest resumable by a later legitimate ingestion.
        """
        with self._db.acquire_project_lock():
            return self._ingest(paths, watch, purpose="rehearsal", rehearse=True)

    def recover(self, paths: Dict[str, str]) -> List["_recovery.RunRecovery"]:
        """Recover an interrupted rehearsal for this manifest.

        The project advisory lock is the safety boundary: a live loader holds it for the
        whole run, so recovery cannot terminate a legitimate active ingestion -- it refuses
        with ``LoaderLockContention`` instead. Once the lock is held, any admission still
        ``open`` belongs to a dead process, because a live one would be holding the lock.

        Recovery closes only orphaned ``rehearsal`` admissions and returns a stuck
        ``loading`` run to ``pending`` so the same manifest can be ingested legitimately.
        It is idempotent: a second call finds no open admission and changes nothing.
        """
        if not paths:
            return []
        source_path = os.path.dirname(os.path.abspath(next(iter(paths.values()))))
        manifest = _sources.discover(source_path)
        digest = manifest.manifest_digest()
        with self._db.acquire_project_lock():
            runs = self._audit.runs_for_manifest(digest)
            if not runs:
                return [_recovery.RunRecovery(
                    load_run_id=0, manifest_sha256=digest,
                    note="no run recorded for this manifest")]
            recoverer = _recovery.Recoverer(self._db, self._audit)
            return [recoverer.recover_run(entry["load_run_id"], manifest_sha256=digest)
                    for entry in runs]

    def _ingest(self, paths: Dict[str, str], watch,
                purpose: str, rehearse: bool) -> RunReport:
        # Approved disk/WAL/RAM floors are checked before any run identity, so a breach
        # writes no run, no admission and no event. Measure the filesystem that actually
        # holds the sources, not the process working directory.
        source_path = None
        if paths:
            source_path = os.path.dirname(os.path.abspath(next(iter(paths.values()))))
        self._resources.check_admission(path=source_path)

        # Source discovery and validation is the run's identity: the four approved files,
        # their SHA-256 fingerprints, sizes and headers. A missing/changed/unreadable file
        # refuses here, before any loader work.
        manifest = None
        run_notes = "rehearsal attempt" if rehearse else "ingestion attempt"
        if paths:
            manifest = _sources.discover(source_path)
            digest = manifest.manifest_digest()
            existing = self._audit.find_run_by_manifest(digest)
            if existing and existing["load_status"] == "validated":
                raise AlreadyIngested(
                    "duplicate validated run %d for manifest %s"
                    % (existing["load_run_id"], digest))
            if existing:
                # Interrupted ingestion: resume the same run identity rather than fork a
                # second one that would double-load the same source.
                run_id = existing["load_run_id"]
                # Re-label the run for the phase that is starting; per-attempt history is
                # authoritative in audit.admission, this is operator-facing context only.
                self._audit.set_run_notes(run_id, run_notes)
            else:
                run_id = self._audit.create_run(
                    self._label, manifest_sha256=digest, notes=run_notes)
        else:
            run_id = self._audit.create_run(self._label, notes=run_notes)
        self._audit.set_run_status(run_id, "loading")
        attempt_id = self._audit.admit(run_id, purpose)
        report_obj = RunReport(load_run_id=run_id, attempt_id=attempt_id)

        by_name = manifest.by_name() if manifest else {}
        loaded_files = []
        # A rehearsal is referentially connected: stg.previous_application and stg.bureau
        # reference stg.application, so all four files share one transaction and one final
        # ROLLBACK. Per-file rollback would discard the parents before the children are
        # checked and the rehearsal would fail on its own foreign keys.
        shared = self._loader.begin_transaction() if (rehearse and paths) else None
        # Parents before children: stg.previous_application and stg.bureau reference
        # stg.application within the same run.
        for filename in _sources.R1_FILES:
            if filename not in paths:
                continue
            role = sc.role_for(filename)
            path = paths[filename]
            state = by_name.get(filename)
            if state is not None:
                sha256, size = state.sha256, state.size_bytes
            else:
                sha256, size = self.fingerprint(path)
            # VerifiedStream re-reads the bytes and proves they match the registered
            # fingerprint before each file transaction commits.
            with _sources.VerifiedStream(path, sha256, size) as stream:
                file_report = self._loader.load_file(
                    run_id, attempt_id, role, stream, sha256, size, watch=watch,
                    rehearsal=rehearse, transaction=shared)
            report_obj.files.append(file_report)
            loaded_files.append((role, file_report))
            report_obj.events.append("%s:%s" % (role.name, file_report.state))
            # A confirmed failure or a lost acknowledgement closes the attempt. Continuing
            # would emit file_started on a terminal attempt, which the ledger refuses, so
            # stop here and let the run outcome be read from the attempt state below.
            if file_report.state in ("failed", "uncertain"):
                break

        totals = {}
        for role, file_report in loaded_files:
            if file_report.state in ("loaded", "loaded_already"):
                totals[file_report.role] = file_report.rows
        report_obj.totals = totals

        if shared is not None:
            expected_count = len([name for name in _sources.R1_FILES if name in paths])
            complete = (len(report_obj.files) == expected_count
                        and all(entry.state == "rehearsed" for entry in report_obj.files))
            if complete:
                # One acknowledgement for the whole rehearsal, then ROLLBACK: every staged
                # row and every completion event written above is discarded together.
                shared.finish([], rollback_only=True)
            # On a confirmed failure load_file already aborted the shared transaction.

        state = self._audit.attempt_state(attempt_id) or {}
        if state.get("status") != "open":
            if rehearse:
                # Nothing a rehearsal wrote survives, so the run is ready to retry rather
                # than appearing to be an interrupted real load.
                self._audit.set_run_status(run_id, "pending")
            report_obj.closed = state.get("status", "open")
            return report_obj

        if rehearse:
            # Close the rehearsal attempt with its own committed outcome; the data it
            # touched is already gone. The run is never marked validated and reporting is
            # never activated.
            self._audit.event(run_id, attempt_id, "attempt_closed", outcome="rehearsed",
                              details={"files_rehearsed": len(report_obj.files)})
            self._audit.set_run_status(run_id, "pending")
            report_obj.closed = "rehearsed"
            return report_obj

        # A committed load is not merely an INSERT that returned: prove the ledger, the
        # staged rows and the in-process counts agree before declaring success.
        if loaded_files:
            reconciler = _recon.Reconciler(self._db)
            # A resumed run redelivers an already-loaded file with no in-process row count;
            # that count is unknown here (not zero), so reconciliation must rely on the
            # durable ledger/staging counts rather than compare against 0.
            files_arg = [(role, fr.source_file_id, None,
                          None if fr.state == "loaded_already" else fr.rows)
                         for role, fr in loaded_files
                         if fr.source_file_id
                         and fr.state in ("loaded", "loaded_already")]
            expected_present = [f for f in _sources.R1_FILES if f in paths]
            try:
                reconciliation = reconciler.reconcile_run(
                    run_id, files_arg, expected_file_names=expected_present,
                    require_validated=False, attempt_id=attempt_id)
                reconciler.assert_complete(reconciliation)
            except (_recon.ReconciliationError, _db.DatabaseError) as failure:
                self._audit.set_run_status(run_id, "failed")
                try:
                    self._audit.event(run_id, attempt_id, "attempt_closed",
                                      outcome="reconciliation_failed",
                                      details={"error": str(failure)[:200]})
                except audit.RuleViolation:
                    pass
                report_obj.closed = "failed"
                report_obj.events.append("reconciliation_failed")
                return report_obj

        try:
            self._audit.event(run_id, attempt_id, "reconciliation_recorded",
                              details={"row_totals": totals})
            self._audit.event(run_id, attempt_id, "validation_recorded",
                              details={"files_loaded": len(report_obj.files)})
            self._audit.event(run_id, attempt_id, "attempt_closed", outcome="completed",
                              details={"row_totals": totals})
            self._audit.complete_run(run_id)
            report_obj.closed = "closed"
        except audit.RuleViolation as error:
            report_obj.closed = "refused:" + error.reason
        return report_obj
