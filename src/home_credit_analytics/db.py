"""PostgreSQL driver using one psql process per file transaction.

The transaction boundary is the design boundary: a whole file is one transaction, the
streamed ``COPY`` is not a commit point, and the completion event is written inside the
same transaction as the data.
"""

from __future__ import annotations

import hashlib
import re
import select
import subprocess
import time
from typing import Iterable, List, Optional, Sequence

from .limits import FileTransactionBudget

_SENTINEL = "__HCA_RESULT__"
_REJECTED = re.compile(r"^(ERROR:.*)$", re.MULTILINE)

# One project-scoped advisory-lock key, derived deterministically from the project name.
# It is an identity namespace, not a tunable threshold and not a server setting.
LOADER_LOCK_KEY = int.from_bytes(
    hashlib.sha256(b"home-credit-analytics:loader-ownership").digest()[:8],
    "big", signed=True)
_OWNERSHIP_SENTINEL = "__HCA_LOADER_OWNED__"
_OWNERSHIP_WAIT_SECONDS = 30.0  # same process-wait bound already used by Transaction.abort


def _server_reason(stderr: str) -> str:
    """Only the server's own error line: the DETAIL line that follows repeats source values."""
    return _REJECTED.search(stderr).group(1)[:200]


class DatabaseError(Exception):
    def __init__(self, reason, output=""):
        self.reason = reason
        self.output = output
        super(DatabaseError, self).__init__(reason)


class LoaderLockContention(DatabaseError):
    """Another worker owns project loader ownership; no source work was started."""


class Transaction(object):
    """An open psql process whose stdin is being written."""

    def __init__(self, process, budget, started_at):
        self._process = process
        self._budget = budget
        self._started_at = started_at
        self._closed = False
        self.written_bytes = 0

    def write(self, text: str) -> None:
        data = text.encode("utf-8")
        self._process.stdin.write(data)
        self.written_bytes += len(data)

    def check_budget(self, progress: int = 0) -> None:
        """The approved wall-clock guard, asked at every batch boundary.

        A breach here stops the file; it does not prove the transaction rolled back, which
        is why the caller must reconcile the outcome rather than assume it.
        """
        self._budget.check(self._started_at, progress)

    def elapsed(self) -> float:
        """Elapsed wall-clock seconds of this open file transaction."""
        return time.monotonic() - self._started_at

    def finish(self, tail_sql: Sequence[str] = (), rollback_only: bool = False) -> str:
        if self._closed:
            raise DatabaseError("TRANSACTION_ALREADY_FINISHED")
        self._closed = True
        for statement in tail_sql:
            self.write(statement.rstrip() + "\n")
        if rollback_only:
            # A controlled rollback-only rehearsal: the data and its completion event are
            # undone together, so a later reconciliation can prove the ledger is unchanged.
            # The sentinel still proves the statements ran; ROLLBACK then discards them, so
            # the acknowledgement is "executed and rolled back", never "commit uncertain".
            self.write("SELECT '%s';\n" % _SENTINEL)
            self.write("ROLLBACK;\n")
        else:
            self.write("SELECT '%s';\n" % _SENTINEL)
            self.write("COMMIT;\n")
        try:
            self._process.stdin.close()
        except (BrokenPipeError, ValueError):
            pass
        output = self._process.stdout.read().decode("utf-8", "replace")
        stderr = self._process.stderr.read().decode("utf-8", "replace")
        self._close_pipes()
        code = self._process.wait()
        if code == 0 and _SENTINEL in output:
            return output
        if _REJECTED.search(stderr):
            # ON_ERROR_STOP means the server aborted before COMMIT: a confirmed rejection,
            # not a lost acknowledgement. Confusing the two would block a run over a bad row.
            raise DatabaseError("TRANSACTION_REJECTED %s" % _server_reason(stderr), output)
        raise UncertainCommit("TRANSACTION_OUTCOME code=%s %s" % (code, stderr.strip()[-400:]))

    def abort(self, reason: str) -> None:
        """Close the stream without COMMIT. The server rolls the transaction back."""
        if not self._closed:
            self._closed = True
            try:
                self.write("ROLLBACK;\n")
                self._process.stdin.close()
            except (BrokenPipeError, ValueError):
                pass
        if self._process.poll() is None:
            try:
                self._process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait()
        self._close_pipes()
        self.reason = reason

    def _close_pipes(self) -> None:
        """One psql process per file transaction: its pipes must not outlive it.

        A four-file run opens four processes; leaving their descriptors open would
        accumulate across retries and rehearsal runs until the worker cannot fork again.
        """
        for pipe in (self._process.stdin, self._process.stdout, self._process.stderr):
            try:
                pipe.close()
            except (OSError, ValueError):
                pass


class UncertainCommit(DatabaseError):
    """The acknowledgement was lost or the process died: the outcome must be reconciled."""


class ProjectLock(object):
    """Project-wide loader ownership, held by one dedicated psql session.

    A session-level advisory lock is released by PostgreSQL when its backend
    disconnects, so a crashed, killed or disconnected worker cannot leave a
    permanent lock. No external locking service and no server setting is used.
    ``pg_try_advisory_lock`` makes contention an immediate, explicit refusal
    instead of an unbounded wait.
    """

    def __init__(self, process, key=LOADER_LOCK_KEY,
                 wait_seconds=_OWNERSHIP_WAIT_SECONDS, reader=None):
        self._process = process
        self._key = key
        self._wait_seconds = wait_seconds
        self._reader = reader
        self._closed = False

    def acquire(self):
        script = (
            "DO $$ BEGIN\n"
            "  IF NOT pg_try_advisory_lock(%d) THEN\n"
            "    RAISE EXCEPTION 'LOADER_LOCK_CONTENTION';\n"
            "  END IF;\n"
            "END $$;\n"
            "SELECT '%s';\n" % (self._key, _OWNERSHIP_SENTINEL))
        try:
            self._process.stdin.write(script.encode("utf-8"))
        except (BrokenPipeError, ValueError, OSError) as error:
            detail = self._terminate() + str(error)
            self._fail("LOADER_LOCK_UNAVAILABLE", detail)
        line = self._read_sentinel()
        if _OWNERSHIP_SENTINEL not in line:
            detail = self._terminate()
            if "LOADER_LOCK_CONTENTION" in detail:
                self._fail("LOADER_LOCK_CONTENTION", detail)
            self._fail("LOADER_LOCK_UNAVAILABLE", detail)
        return self

    def _read_sentinel(self):
        if self._reader is not None:
            return self._reader()
        ready, _, _ = select.select([self._process.stdout], [], [],
                                    self._wait_seconds)
        if not ready:
            return ""
        raw = self._process.stdout.readline()
        return raw.decode("utf-8", "replace") if raw else ""

    def release(self):
        if self._closed:
            return
        self._closed = True
        try:
            self._process.stdin.write(
                ("SELECT pg_advisory_unlock(%d);\n\\q\n" % self._key).encode("utf-8"))
            self._process.stdin.close()
        except (BrokenPipeError, ValueError, OSError):
            # The session is gone; PostgreSQL has already dropped the session lock.
            pass
        self._wait_for_exit()

    def _wait_for_exit(self):
        if self._process.poll() is None:
            try:
                self._process.wait(timeout=self._wait_seconds)
            except subprocess.TimeoutExpired:
                # Killing the session is itself a safe release.
                self._process.kill()
                self._process.wait()
        for pipe in (self._process.stdin, self._process.stdout, self._process.stderr):
            try:
                pipe.close()
            except (OSError, ValueError):
                pass

    def _terminate(self):
        if self._process.poll() is None:
            self._process.kill()
        try:
            err = self._process.stderr.read().decode("utf-8", "replace")
            out = self._process.stdout.read().decode("utf-8", "replace")
        except (OSError, ValueError):
            err, out = "", ""
        self._wait_for_exit()
        return (err or out or "psql ended before the ownership handshake").strip()[-400:]

    def _fail(self, reason, detail):
        self._closed = True
        if reason == "LOADER_LOCK_CONTENTION":
            raise LoaderLockContention(reason, detail)
        raise DatabaseError(reason, detail)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.release()
        return False


class Database(object):
    def __init__(self, command: Sequence[str], dbname: str, role: str,
                 budget: Optional[FileTransactionBudget] = None, quiet: bool = True):
        self._command = list(command)
        self._dbname = dbname
        self._role = role
        self._budget = budget or FileTransactionBudget()
        self._quiet = quiet
        self.statement_log: List[str] = []

    def acquire_project_lock(self, reader=None) -> ProjectLock:
        """Hold exclusive project loader ownership for the lifetime of one run.

        This opens one extra psql session with no ``-c`` so it stays alive while the
        run's own short-lived statements and file transactions run in other sessions.
        The caller must use it as a context manager so every exit path releases it.
        """
        process = subprocess.Popen(self._psql([]), stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   bufsize=0)
        return ProjectLock(process, reader=reader).acquire()

    def _psql(self, extra: Sequence[str]) -> List[str]:
        # -q matters: without it psql prints the command tag after a RETURNING row, so the
        # last output line of an INSERT is "INSERT 0 1" rather than the generated identity.
        return self._command + ["psql", "-U", self._role, "-d", self._dbname,
                                "-v", "ON_ERROR_STOP=1", "-At", "-q"] + list(extra)

    def query(self, sql: str) -> str:
        """One statement, its own transaction, result text back."""
        self.statement_log.append(sql)
        process = subprocess.Popen(self._psql(["-c", sql]), stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        out, err = process.communicate(b"")
        text = out.decode("utf-8", "replace")
        if process.returncode != 0:
            raise DatabaseError(err.decode("utf-8", "replace").strip() or "QUERY_FAILED", text)
        return text.strip()

    def begin(self, head_sql: Iterable[str]) -> Transaction:
        """Start one transaction; the caller streams the body and then finishes it."""
        statements = ["BEGIN;\n"]
        for statement in head_sql:
            statements.append(statement.rstrip() + ";\n")
        script = "".join(statements)
        self.statement_log.append(script[:4000])
        process = subprocess.Popen(self._psql([]), stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   bufsize=0)
        process.stdin.write(script.encode("utf-8"))
        return Transaction(process, self._budget, time.monotonic())
