"""Driver tests: the psql transaction boundary, without a server.

These pin the statements actually written to the process, the acknowledgement rule, and the
fact that no credential ever reaches the command line or the environment.
"""

from __future__ import annotations

import io
import unittest
from unittest import mock

from home_credit_analytics import db as _db, limits


class RecordingPipe(object):
    """A stdin stand-in that keeps its bytes after close, like a real pipe drained by psql."""

    def __init__(self):
        self.buffer = bytearray()
        self.closed = False

    def write(self, data):
        if self.closed:
            raise ValueError("write on closed pipe")
        self.buffer += data

    def close(self):
        self.closed = True


class FakeProcess(object):
    def __init__(self, stdout=b"", stderr=b"", code=0):
        self.stdin = RecordingPipe()
        self.stdout = io.BytesIO(stdout)
        self.stderr = io.BytesIO(stderr)
        self.returncode = code
        self.killed = False

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        self.killed = True

    def communicate(self, data=b""):
        self.stdin.write(data)
        return self.stdout.read(), self.stderr.read()

    def written(self):
        return bytes(self.stdin.buffer).decode("utf-8")


class StubPopen(object):
    def __init__(self, process):
        self.process = process
        self.calls = []

    def __call__(self, command, **kwargs):
        self.calls.append((command, kwargs))
        return self.process


class DatabaseCommandTest(unittest.TestCase):
    def build(self, process, **kwargs):
        stub = StubPopen(process)
        database = _db.Database(["/Applications/Docker.app/Contents/Resources/bin/docker",
                                "exec", "-i", "synthetic-container"],
                                "homecredit", "homecredit_loader", **kwargs)
        patcher = mock.patch.object(_db.subprocess, "Popen", stub)
        patcher.start()
        self.addCleanup(patcher.stop)
        return database, stub

    def test_command_names_only_the_role_and_database(self):
        database, stub = self.build(FakeProcess(stdout=b"1\n"))
        database.query("SELECT 1")
        command, kwargs = stub.calls[0]
        joined = " ".join(command)
        self.assertIn("psql", command)
        self.assertIn("-U", command)
        self.assertIn("homecredit_loader", command)
        self.assertIn("-v", command)
        self.assertIn("ON_ERROR_STOP=1", joined)
        self.assertNotIn("password", joined.lower())
        self.assertNotIn("-W", command)
        self.assertEqual(kwargs.get("env"), None)

    def test_psql_output_is_tuples_only(self):
        database, stub = self.build(FakeProcess(stdout=b"1\n"))
        database.query("SELECT 1")
        command, _ = stub.calls[0]
        # -At unaligned/no headers and -q no command tags: without -q the last line of an
        # INSERT ... RETURNING is "INSERT 0 1", not the generated identity.
        self.assertIn("-At", command)
        self.assertIn("-q", command)

    def test_begin_opens_one_transaction_with_the_caller_head(self):
        process = FakeProcess(stdout=b"__HCA_RESULT__\n")
        database, stub = self.build(process)
        transaction = database.begin(["SET statement_timeout = '10min'"])
        written = process.written()
        self.assertTrue(written.startswith("BEGIN;\n"))
        self.assertIn("SET statement_timeout = '10min';", written)

    def test_a_finished_or_aborted_transaction_releases_its_pipes(self):
        # One psql process per file transaction: leaked descriptors accumulate over a run.
        process = FakeProcess(stdout=b"__HCA_RESULT__\n")
        database, _ = self.build(process)
        database.begin(["SELECT 1"]).finish(["SELECT 2;"])
        self.assertTrue(process.stdin.closed)
        self.assertTrue(process.stdout.closed)
        self.assertTrue(process.stderr.closed)

        aborted = FakeProcess()
        database, _ = self.build(aborted)
        transaction = database.begin(["SELECT 1"])
        transaction.abort("TEST")
        self.assertTrue(aborted.stdin.closed)
        self.assertTrue(aborted.stdout.closed)
        self.assertTrue(aborted.stderr.closed)

    def test_finish_emits_the_sentinel_then_commit(self):
        process = FakeProcess(stdout=b"__HCA_RESULT__\n")
        database, stub = self.build(process)
        transaction = database.begin(["SET ROLE homecredit_loader"])
        transaction.write("COPY stg.bureau FROM stdin\n")
        transaction.write("\\.\n")
        output = transaction.finish(["SELECT 1;"])
        written = process.written()
        self.assertIn("__HCA_RESULT__", output)
        self.assertTrue(written.endswith("COMMIT;\n"))
        self.assertLess(written.index("__HCA_RESULT__"), written.index("COMMIT;"))
        self.assertLess(written.index("SELECT 1;"), written.index("__HCA_RESULT__"))

    def test_missing_sentinel_is_an_uncertain_commit(self):
        process = FakeProcess(stdout=b"ERROR\n", stderr=b"server closed the connection",
                             code=0)
        database, _ = self.build(process)
        transaction = database.begin([])
        with self.assertRaises(_db.UncertainCommit):
            transaction.finish([])

    def test_nonzero_exit_after_the_ack_is_uncertain_too(self):
        process = FakeProcess(stdout=b"__HCA_RESULT__\n", stderr=b"terminated", code=137)
        database, _ = self.build(process)
        transaction = database.begin([])
        with self.assertRaises(_db.UncertainCommit):
            transaction.finish([])

    def test_abort_rolls_back_without_a_commit(self):
        process = FakeProcess()
        database, _ = self.build(process)
        transaction = database.begin([])
        transaction.write("COPY stg.bureau FROM stdin\n")
        transaction.abort("ParseFailure:WIDTH_MISMATCH")
        written = process.written()
        self.assertIn("ROLLBACK;", written)
        self.assertNotIn("COMMIT;", written)
        self.assertEqual(transaction.reason, "ParseFailure:WIDTH_MISMATCH")

    def test_finished_transaction_cannot_be_committed_twice(self):
        process = FakeProcess(stdout=b"__HCA_RESULT__\n")
        database, _ = self.build(process)
        transaction = database.begin([])
        transaction.finish([])
        with self.assertRaises(_db.DatabaseError):
            transaction.finish([])

    def test_a_server_error_is_a_rejection_not_uncertainty(self):
        stderr = (b"ERROR:  duplicate key value violates unique constraint \"application_pkey\"\n"
                  b"DETAIL:  Key (load_run_id, sk_id_curr)=(7, 1000001) already exists.\n")
        process = FakeProcess(stderr=stderr, code=3)
        database, _ = self.build(process)
        transaction = database.begin([])
        with self.assertRaises(_db.DatabaseError) as caught:
            transaction.finish([])
        self.assertNotIsInstance(caught.exception, _db.UncertainCommit)
        self.assertIn("duplicate key value violates unique constraint", str(caught.exception))
        self.assertNotIn("1000001", str(caught.exception))

    def test_a_killed_connection_stays_uncertain(self):
        process = FakeProcess(stdout=b"", stderr=b"", code=-9)
        database, _ = self.build(process)
        transaction = database.begin([])
        with self.assertRaises(_db.UncertainCommit):
            transaction.finish([])

    def test_query_failure_raises_with_the_server_reason(self):
        process = FakeProcess(stderr=b"ERROR:  permission denied for schema stg", code=1)
        database, _ = self.build(process)
        with self.assertRaises(_db.DatabaseError) as caught:
            database.query("INSERT INTO stg.bureau VALUES (1)")
        self.assertIn("permission denied for schema stg", str(caught.exception))


class FileTransactionBudgetTest(unittest.TestCase):
    def test_warning_then_cancellation(self):
        now = [0.0]
        budget = limits.FileTransactionBudget(clock=lambda: now[0])
        budget.check(0.0, 10)
        now[0] = 45 * 60
        with self.assertRaises(limits.LimitBreached) as caught:
            budget.check(0.0, 10)
        self.assertIn("FILE_TRANSACTION_WARNING", str(caught.exception))
        now[0] = 60 * 60
        with self.assertRaises(limits.LimitBreached) as caught:
            budget.check(0.0, 11)
        self.assertIn("FILE_TRANSACTION_CANCELLED", str(caught.exception))

    def test_approved_durations(self):
        self.assertEqual(limits.FILE_TRANSACTION_WARNING_SECONDS, 45 * 60)
        self.assertEqual(limits.FILE_TRANSACTION_CANCEL_SECONDS, 60 * 60)
        self.assertEqual(limits.STATEMENT_TIMEOUT, "10min")
        self.assertEqual(limits.BATCH_MAX_RECORDS, 1000)
        self.assertEqual(limits.BATCH_MAX_PAYLOAD_BYTES, 8 * 1024 * 1024)
        self.assertEqual(limits.MAX_EVENTS_PER_RUN, 1000)
        self.assertEqual(limits.MAX_EVENT_DETAILS_BYTES, 16 * 1024)
        self.assertEqual(limits.MIN_FREE_HOST_RAM_BYTES, 1024 ** 3)
        self.assertEqual(limits.POSTGRES_STORAGE_FLOOR_BYTES, 20 * 1024 ** 3)
        self.assertEqual(limits.POSTGRES_STORAGE_WARNING_BYTES, 40 * 1024 ** 3)
        self.assertEqual(limits.WAL_RESERVE_BYTES, 4 * 1024 ** 3)


class ProjectLockTest(unittest.TestCase):
    """Session-scoped loader ownership, without a server."""

    def lock(self, process, reader):
        return _db.ProjectLock(process, reader=reader)

    def test_acquire_writes_a_try_lock_and_release_writes_an_unlock(self):
        process = FakeProcess()
        lock = self.lock(process, lambda: _db._OWNERSHIP_SENTINEL)
        self.assertIs(lock.acquire(), lock)
        written = process.written()
        self.assertIn("pg_try_advisory_lock(%d)" % _db.LOADER_LOCK_KEY, written)
        self.assertIn("LOADER_LOCK_CONTENTION", written)
        with lock:
            pass
        self.assertIn("pg_advisory_unlock(%d)" % _db.LOADER_LOCK_KEY, process.written())

    def test_contention_is_refused_without_source_work(self):
        process = FakeProcess(stderr=b"ERROR:  LOADER_LOCK_CONTENTION\n")
        with self.assertRaises(_db.LoaderLockContention) as caught:
            self.lock(process, lambda: "").acquire()
        self.assertEqual(caught.exception.reason, "LOADER_LOCK_CONTENTION")
        self.assertTrue(process.killed or process.poll() is not None)

    def test_a_disconnected_holder_fails_closed_and_terminates_the_session(self):
        # code=None models a psql process that is still alive but never answers.
        process = FakeProcess(code=None)
        with self.assertRaises(_db.DatabaseError) as caught:
            self.lock(process, lambda: "").acquire()
        self.assertEqual(caught.exception.reason, "LOADER_LOCK_UNAVAILABLE")
        self.assertTrue(process.killed)

    def test_acquire_project_lock_opens_a_persistent_session_with_no_credentials(self):
        process = FakeProcess()
        stub = StubPopen(process)
        database = _db.Database(["docker", "exec", "-i", "synthetic-container"],
                                "homecredit", "homecredit_loader")
        patcher = mock.patch.object(_db.subprocess, "Popen", stub)
        patcher.start()
        self.addCleanup(patcher.stop)
        database.acquire_project_lock(reader=lambda: _db._OWNERSHIP_SENTINEL).release()
        command, kwargs = stub.calls[0]
        self.assertIn("psql", command)
        self.assertNotIn("-c", command)  # no -c: the session must stay alive
        self.assertNotIn("password", " ".join(command).lower())
        self.assertEqual(kwargs.get("env"), None)
        self.assertIn("SELECT '%s'" % _db._OWNERSHIP_SENTINEL, process.written())
        self.assertIsInstance(_db.LOADER_LOCK_KEY, int)


if __name__ == "__main__":
    unittest.main()
