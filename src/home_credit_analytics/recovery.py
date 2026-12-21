"""Safe recovery for interrupted attempts.

An attempt is a ledger identity. If the process dies between ``audit.admit`` and a
terminal event, the admission stays ``open`` and its unused slots stay reserved for the
run's lifetime pools. The staging transaction itself is already safe: PostgreSQL rolls an
uncommitted transaction back when its connection dies. What leaks is the reservation and
the ``loading`` run status.

This module closes exactly those orphaned **rehearsal** admissions using the ledger's own
``attempt_failed`` -> ``attempt_closed`` pair, then returns the run to ``pending``. It is
deliberately narrow:

* it runs only under the project advisory lock, so it cannot race a live ingestion --
  a live holder makes the lock attempt fail and recovery refuses;
* it only closes admissions whose purpose is ``rehearsal`` and whose status is ``open``;
* ``uncertain`` attempts are left for a resolution control, never silently closed;
* a run that still holds any open admission is never reset, so an interrupted *complete*
  attempt cannot be disguised as an idle run;
* event identities are deterministic, so a repeated recovery redelivers for free and
  releases capacity exactly once.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List

STAGING_TABLES = ("stg.application", "stg.previous_application", "stg.bureau")

# Constant so a retried close produces the identical event content the ledger already
# committed (its redelivery check compares reason and details as well as the id).
INTERRUPTED_REASON = "process interrupted before a terminal event"
INTERRUPTED_DETAILS = {"recovery": "interrupted_attempt"}


class RecoveryRefused(Exception):
    """The durable state does not permit an automatic recovery."""


@dataclass
class AttemptRecovery:
    attempt_id: str
    purpose: str
    status_before: str
    action: str
    detail: str = ""


@dataclass
class RunRecovery:
    load_run_id: int
    manifest_sha256: str = ""
    status_before: str = "-"
    status_after: str = "-"
    attempts: List[AttemptRecovery] = field(default_factory=list)
    staging: Dict[str, int] = field(default_factory=dict)
    reserved_before: Dict[str, int] = field(default_factory=dict)
    reserved_after: Dict[str, int] = field(default_factory=dict)
    note: str = ""
    problems: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems

    def as_dict(self) -> dict:
        return {
            "load_run_id": self.load_run_id,
            "manifest_sha256": self.manifest_sha256,
            "status_before": self.status_before,
            "status_after": self.status_after,
            "attempts": [{"attempt_id": a.attempt_id, "purpose": a.purpose,
                          "status_before": a.status_before, "action": a.action,
                          "detail": a.detail} for a in self.attempts],
            "staging": dict(self.staging),
            "reserved_before": dict(self.reserved_before),
            "reserved_after": dict(self.reserved_after),
            "note": self.note,
            "ok": self.ok, "problems": list(self.problems),
        }


class Recoverer(object):
    """Close orphaned rehearsal admissions and restore the run to an idle state."""

    def __init__(self, database, audit_client):
        self._db = database
        self._audit = audit_client

    def _staging_counts(self, run_id: int) -> Dict[str, int]:
        return {table: int(self._db.query(
            "SELECT count(*) FROM %s WHERE load_run_id = %d" % (table, run_id)))
            for table in STAGING_TABLES}

    def recover_run(self, run_id: int, manifest_sha256: str = "") -> RunRecovery:
        status_before = self._db.query(
            "SELECT load_status FROM audit.load_run WHERE load_run_id = %d" % run_id).strip()
        if not status_before:
            raise RecoveryRefused("RUN_MISSING %d" % run_id)

        result = RunRecovery(load_run_id=run_id, manifest_sha256=manifest_sha256,
                             status_before=status_before, status_after=status_before,
                             reserved_before=self._audit.reserved_slots(run_id))

        for admission in self._audit.admissions(run_id):
            if admission["status"] not in ("open", "uncertain"):
                continue
            if admission["purpose"] != "rehearsal":
                result.attempts.append(AttemptRecovery(
                    admission["attempt_id"], admission["purpose"], admission["status"],
                    "skipped_non_rehearsal",
                    "only rehearsal attempts are recovered automatically"))
                continue
            if admission["status"] == "uncertain":
                result.attempts.append(AttemptRecovery(
                    admission["attempt_id"], admission["purpose"], admission["status"],
                    "left_for_control",
                    "an uncertain attempt must be resolved by a resolution control"))
                continue
            outcome = self._audit.close_attempt(
                run_id, admission["attempt_id"], outcome="interrupted",
                reason=INTERRUPTED_REASON, details=INTERRUPTED_DETAILS)
            action = "closed" if outcome == "closed" else "already_closed"
            result.attempts.append(AttemptRecovery(
                admission["attempt_id"], admission["purpose"], admission["status"],
                action, "attempt_failed -> attempt_closed"))

        result.staging = self._staging_counts(run_id)
        result.reserved_after = self._audit.reserved_slots(run_id)

        if any(result.staging.values()):
            result.problems.append(
                "STAGING_ROWS_PRESENT " +
                ",".join("%s=%d" % (t, n) for t, n in result.staging.items() if n))
        if result.reserved_after["ordinary"] or result.reserved_after["protected"]:
            result.problems.append(
                "OPEN_ATTEMPT_REMAINS ordinary=%d protected=%d"
                % (result.reserved_after["ordinary"], result.reserved_after["protected"]))
        if any(a.action == "left_for_control" for a in result.attempts):
            result.problems.append("UNCERTAIN_ATTEMPT_LEFT_FOR_CONTROL")

        # Only a run that is merely stuck in 'loading', with nothing staged and nothing
        # still reserved, is returned to 'pending'. A validated/active/failed run is never
        # rewritten, and a run with a remaining open attempt is never disguised as idle.
        if status_before == "loading" and result.ok:
            self._audit.set_run_status(run_id, "pending")
            result.status_after = "pending"

        return result
