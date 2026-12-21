"""Audit client: admission, event writes and reconciliation against audit.* in the database.

The rules themselves live in the migrated PostgreSQL functions, not here -- this module only
calls them and reports what the server decided. That ordering matters: the same rules must
hold for any other writer, so enforcing them in Python would give a boundary that a different
client could walk straight past.
"""

from __future__ import annotations

import json
import uuid
from typing import Optional

from . import db as _db

_RULE_TOKENS = (
    "ADMIT_REFUSED_RUN_STATUS", "ADMIT_REFUSED_ORDINARY", "ADMIT_REFUSED_PROTECTED",
    "ADMIT_REFUSED_LIFECYCLE", "ADMIT_REFUSED_EVENT_TOTAL",
    "ADMIT_REFUSED_UNKNOWN_PURPOSE", "ADMIT_REFUSED_MISSING_REFERENCE",
    "ADMIT_REFUSED_UNEXPECTED_REFERENCE", "STATUS_BLOCK_UNRESOLVED_ATTEMPT",
    "NO_ORDINARY_SLOT", "NO_PROTECTED_SLOT", "PROTECTED_POOL_EXHAUSTED",
    "LIFECYCLE_POOL_EXHAUSTED", "TERMINAL_ALREADY_RECORDED", "INTEGRITY_FAILURE",
    "CYCLE_ALLOWANCE_EXHAUSTED", "CYCLE_REQUIRED",
    "FORBIDDEN_COMBINATION_FINAL_CYCLE_REQUIRES_EU_NOT_BARE_E",
    "FORBIDDEN_COMBINATION_OUTCOME_ALREADY_COMMITTED",
    "FORBIDDEN_COMBINATION_NONFINAL_CYCLE_MUST_RECORD_OUTCOME",
    "FORBIDDEN_COMBINATION_CONTROL_EVENT_ON_ATTEMPT",
    "FORBIDDEN_COMBINATION_ATTEMPT_EVENT_ON_CONTROL",
)


class RuleViolation(Exception):
    """The server refused, and the refusal wrote nothing."""

    def __init__(self, reason, detail=""):
        self.reason = reason
        self.detail = detail
        super(RuleViolation, self).__init__(reason)

    @classmethod
    def from_error(cls, error):
        text = str(error)
        for token in _RULE_TOKENS:
            if token in text:
                return cls(token, text)
        return cls("DATABASE_ERROR", text)


def _sql_text(value) -> str:
    if value is None:
        return "NULL"
    return "'" + str(value).replace("'", "''") + "'"


def new_identity() -> str:
    """Loader-side attempt and event identities. The parser never allocates these."""
    return str(uuid.uuid4())


class AuditClient(object):
    def __init__(self, database):
        self._db = database

    # ------------------------------------------------------------- run and file identity

    def create_run(self, dataset_label, manifest_sha256=None, transform_version=None,
                   notes=None) -> int:
        out = self._db.query(
            "INSERT INTO audit.load_run (dataset_label, source_manifest_sha256, "
            "transform_version, load_status, started_at, notes) VALUES (%s, %s, %s, "
            "'pending', now(), %s) RETURNING load_run_id"
            % (_sql_text(dataset_label), _sql_text(manifest_sha256),
               _sql_text(transform_version), _sql_text(notes)))
        return int(out.splitlines()[-1])

    def set_run_status(self, run_id, status) -> None:
        self._db.query("UPDATE audit.load_run SET load_status = %s WHERE load_run_id = %d"
                       % (_sql_text(status), run_id))

    def set_run_notes(self, run_id, notes) -> None:
        """Describe the run's current phase (rehearsal vs ingestion) for operators.

        ``notes`` is free text and is never the authority -- ``audit.admission.purpose``
        is. It exists so a run left by a rehearsal cannot be mistaken for a production
        load when only ``audit.load_run`` is inspected.
        """
        self._db.query("UPDATE audit.load_run SET notes = %s WHERE load_run_id = %d"
                       % (_sql_text(notes), run_id))

    def find_run_by_manifest(self, manifest_sha256):
        """Idempotency key: the same four-file fingerprint set is one ingestion identity.

        Returns the most recent matching run's id, status and reporting flag, or ``None``
        when this exact input set has never been admitted. The caller refuses a duplicate
        completed load and resumes an interrupted one.

        A validated run always wins over a newer non-validated row. Without that ordering
        a stale rehearsal/interrupted run recorded after a completed load could be resumed
        and reload the same source a second time.
        """
        row = self._db.query(
            "SELECT load_run_id::text || '|' || load_status || '|' || "
            "coalesce(active_for_reporting::text, 'f') FROM audit.load_run "
            "WHERE source_manifest_sha256 = %s "
            "ORDER BY (load_status = 'validated') DESC, load_run_id DESC LIMIT 1"
            % _sql_text(manifest_sha256))
        if not row:
            return None
        run_id, status, active = row.split("|")
        return {"load_run_id": int(run_id), "load_status": status,
                "active_for_reporting": active}

    def runs_for_manifest(self, manifest_sha256) -> list:
        """Every run recorded for one fingerprint set, oldest first."""
        raw = self._db.query(
            "SELECT load_run_id::text || '|' || load_status FROM audit.load_run "
            "WHERE source_manifest_sha256 = %s ORDER BY load_run_id"
            % _sql_text(manifest_sha256)).strip()
        return [{"load_run_id": int(identifier), "load_status": status}
                for identifier, status in (line.split("|") for line in raw.splitlines())
                ] if raw else []

    def complete_run(self, run_id) -> None:
        """Mark a reconciled run validated and stamp its finish time. Never activates reporting."""
        self._db.query(
            "UPDATE audit.load_run SET load_status = 'validated', finished_at = now() "
            "WHERE load_run_id = %d" % run_id)

    def register_file(self, run_id, role, sha256, file_bytes, path_reference=None,
                      count_method=None, observed_records=None) -> dict:
        """Register, or reconcile against the existing registration for this role.

        Identical content already loaded is a redelivery and is reported as such; different
        content under the same role is a conflict and is refused before any work.
        """
        existing = self.existing_file(run_id, role)
        if existing is not None:
            if existing["source_sha256"] != sha256:
                raise RuleViolation(
                    "CONFLICTING_FILE_CONTENT",
                    "role %s already registered under a different fingerprint" % role.filename)
            return dict(existing, redelivered=True)
        source_file_id = int(self._db.query(
            "INSERT INTO audit.source_file (load_run_id, file_name, source_role, "
            "included_in_release, source_path_reference, source_sha256, file_bytes, "
            "observed_record_count, count_method, encoding, validation_state) "
            "VALUES (%d, %s, %s, true, %s, %s, %d, %s, %s, 'UTF-8', 'registered') "
            "RETURNING source_file_id"
            % (run_id, _sql_text(role.filename), _sql_text(role.name),
               _sql_text(path_reference), _sql_text(sha256), file_bytes,
               _sql_text(observed_records), _sql_text(count_method))).splitlines()[-1])
        return {"source_file_id": source_file_id, "validation_state": "registered",
                "redelivered": False}

    def existing_file(self, run_id, role) -> Optional[dict]:
        row = self._db.query(
            "SELECT coalesce(source_sha256, '~'), validation_state, source_file_id::text "
            "FROM audit.source_file WHERE load_run_id = %d AND source_role = %s"
            % (run_id, _sql_text(role.name)))
        if not row:
            return None
        sha, state, identifier = row.split("|")
        return {"source_file_id": int(identifier), "validation_state": state,
                "source_sha256": None if sha == "~" else sha}

    def mark_file(self, source_file_id, validation_state, **counts) -> None:
        assignments = ["validation_state = %s" % _sql_text(validation_state)]
        for column, value in counts.items():
            if column not in ("logical_row_count", "accepted_row_count", "rejected_row_count",
                              "excluded_row_count", "flagged_row_count", "validation_notes"):
                raise ValueError("unexpected file count column %s" % column)
            assignments.append("%s = %s" % (column, _sql_text(value)))
        self._db.query("UPDATE audit.source_file SET %s WHERE source_file_id = %d"
                       % (", ".join(assignments), source_file_id))

    # ------------------------------------------------------------- admission and events

    def admit(self, run_id, purpose, resolves_attempt_id=None) -> str:
        attempt_id = new_identity()
        try:
            self._db.query("SELECT audit.admit(%d, %s::uuid, %s, %s)"
                           % (run_id, _sql_text(attempt_id), _sql_text(purpose),
                              _sql_text(resolves_attempt_id)))
        except _db.DatabaseError as error:
            raise RuleViolation.from_error(error)
        return attempt_id

    def event(self, run_id, attempt_id, event_type, source_file_id=None, cycle_no=None,
              outcome=None, reason=None, details=None, inline=False, tail=None,
              resolves_attempt_id=None) -> str:
        """Write one event.

        ``inline`` embeds the call in the caller's open transaction instead of starting its
        own -- which is what a file completion must do, because the completion event and the
        file's data commit together or not at all.
        """
        payload = json.dumps(details or {}, sort_keys=True)
        event_id = event_id_for(event_type, attempt_id=attempt_id,
                                source_file_id=source_file_id, cycle_no=cycle_no,
                                outcome=outcome)
        call = ("SELECT audit.record_event(%d, %s::uuid, %s::uuid, %s, %s, %s, %s, %s, "
                "%s::jsonb, %s)"
                % (run_id, _sql_text(attempt_id), _sql_text(event_id),
                   _sql_text(event_type),
                   "NULL" if source_file_id is None else str(source_file_id),
                   "NULL" if cycle_no is None else str(cycle_no),
                   _sql_text(outcome), _sql_text(reason), _sql_text(payload),
                   "NULL" if resolves_attempt_id is None
                   else "%s::uuid" % _sql_text(resolves_attempt_id)))
        if inline:
            if tail is None:
                raise ValueError("inline events need the open transaction")
            tail.append(call + ";")
            return "QUEUED"
        try:
            return self._db.query(call)
        except _db.DatabaseError as error:
            raise RuleViolation.from_error(error)

    def reconcile_event(self, event_id) -> Optional[dict]:
        """What actually committed for this event id -- the lost-acknowledgement question."""
        row = self._db.query(
            "SELECT event_type || '|' || budget_class || '|' || coalesce(outcome,'~') "
            "FROM audit.load_event WHERE event_id = %s::uuid" % _sql_text(event_id))
        if not row:
            return None
        event_type, budget_class, outcome = row.split("|")
        return {"event_id": event_id, "event_type": event_type,
                "budget_class": budget_class,
                "outcome": None if outcome == "~" else outcome}

    def attempt_state(self, attempt_id) -> Optional[dict]:
        row = self._db.query("SELECT status, ordinary_committed, protected_committed, "
                             "recovery_cycles_used FROM audit.attempt_state(%s::uuid)"
                             % _sql_text(attempt_id))
        if not row:
            return None
        status, ordinary, protected, cycles = row.split("|")
        return {"status": status, "ordinary_committed": int(ordinary),
                "protected_committed": int(protected), "recovery_cycles_used": int(cycles)}

    def admissions(self, run_id) -> list:
        """Every admission for a run, newest last, with its committed slot counts."""
        raw = self._db.query(
            "SELECT attempt_id::text || '|' || purpose || '|' || status || '|' || "
            "ordinary_limit::text || '|' || ordinary_committed::text || '|' || "
            "protected_limit::text || '|' || protected_committed::text "
            "FROM audit.admission WHERE load_run_id = %d ORDER BY admitted_at, attempt_id"
            % run_id).strip()
        result = []
        for line in raw.splitlines() if raw else []:
            attempt_id, purpose, status, o_limit, o_committed, p_limit, p_committed = (
                line.split("|"))
            result.append({
                "attempt_id": attempt_id, "purpose": purpose, "status": status,
                "ordinary_limit": int(o_limit), "ordinary_committed": int(o_committed),
                "protected_limit": int(p_limit), "protected_committed": int(p_committed)})
        return result

    def reserved_slots(self, run_id) -> dict:
        """Capacity held by still-open admissions: limit minus what they already spent.

        This is the roadmap's reservation rule -- an open admission holds its unused slots
        until its own terminal event, so a leaked open admission is a real capacity leak.
        """
        row = self._db.query(
            "SELECT coalesce(sum(ordinary_limit - ordinary_committed), 0)::text || '|' || "
            "coalesce(sum(protected_limit - protected_committed), 0)::text "
            "FROM audit.admission WHERE load_run_id = %d AND status = 'open'" % run_id)
        ordinary, protected = row.split("|")
        return {"ordinary": int(ordinary), "protected": int(protected)}

    def close_attempt(self, run_id, attempt_id, outcome="interrupted",
                      reason=None, details=None) -> str:
        """Close one **open** attempt exactly once: ``attempt_failed`` then ``attempt_closed``.

        Returns ``closed``, ``already_closed`` or ``missing``. The terminal event is what
        releases the admission's reserved slots, and the ledger's status check makes a
        second close a no-op rather than a double release. Event identities are derived
        from (type, attempt, outcome), so retrying after a partial close redelivers the
        already-committed ``attempt_failed`` for free instead of spending another slot.
        """
        state = self.attempt_state(attempt_id)
        if state is None:
            return "missing"
        if state["status"] != "open":
            return "already_closed"
        try:
            self.event(run_id, attempt_id, "attempt_failed", outcome=outcome,
                       reason=reason, details=details)
        except RuleViolation as error:
            if error.reason != "TERMINAL_ALREADY_RECORDED":
                raise
            return "already_closed"
        try:
            self.event(run_id, attempt_id, "attempt_closed", outcome=outcome,
                       details=details)
        except RuleViolation as error:
            if error.reason != "TERMINAL_ALREADY_RECORDED":
                raise
        return "closed"

    def run_pools(self, run_id) -> dict:
        row = self._db.query("SELECT ordinary_committed, protected_committed, "
                             "lifecycle_committed, event_count FROM audit.load_run "
                             "WHERE load_run_id = %d" % run_id)
        values = [int(part) for part in row.split("|")]
        return dict(zip(("ordinary_committed", "protected_committed", "lifecycle_committed",
                         "event_count"), values))


# Each event of an attempt needs its own identity so that exact-content redelivery can be
# recognised by the server. The identity is derived from the logical fact, not stored.
def event_id_for(event_type, attempt_id=None, source_file_id=None, cycle_no=None,
                 outcome=None):
    """Deterministic event identity: the same logical fact always maps to the same UUID.

    The outcome is part of the fact -- the server matches a redelivery on it -- so two
    different outcomes of one event type are two identities, not one overwritten row.
    """
    seed = "|".join(str(part) for part in (event_type, attempt_id, source_file_id, cycle_no,
                                            outcome))
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "home-credit-audit-event:" + seed))
