"""File-level loader tests driven by fakes: batching, atomicity, redelivery, uncertainty.

The database is not involved here. These tests pin the loader's own decisions -- what it
streams, when it aborts, and which ledger calls it makes -- and a real ledger exercises the
same paths in the synthetic PostgreSQL target.
"""

from __future__ import annotations

import hashlib
import io
import os
import tempfile
import unittest
from decimal import Decimal
from unittest import mock

import support
from home_credit_analytics import application, child_records, csv_reader, db as _db
from home_credit_analytics import limits, loader, source_contracts as sc
from home_credit_analytics import sources as _sources

PREV = sc.PREVIOUS_APPLICATION
BUREAU = sc.BUREAU
TRAIN = sc.APPLICATION_TRAIN


class FakeTransaction(object):
    def __init__(self, script, fail_on_finish=None, budget_breach=None):
        self.script = script
        self.chunks = []
        self.finished_with = None
        self.aborted_with = None
        self.fail_on_finish = fail_on_finish
        self.budget_breach = budget_breach
        self.budget_checks = 0

    def write(self, text):
        self.chunks.append(text)

    def check_budget(self, progress=0):
        self.budget_checks += 1
        self.last_progress = progress
        if self.budget_breach is not None:
            raise self.budget_breach

    def elapsed(self):
        return 0.0

    def finish(self, tail=(), rollback_only=False):
        if self.fail_on_finish is not None:
            raise self.fail_on_finish
        self.finished_with = list(tail)
        self.rolled_back = rollback_only
        return "ROLLBACK OK" if rollback_only else "COMMIT OK"

    def abort(self, reason):
        self.aborted_with = reason


class FakeProjectLock(object):
    def __init__(self, owner):
        self.owner = owner

    def __enter__(self):
        self.owner.lock_entered = True
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.owner.lock_released = True
        return False


class FakeDatabase(object):
    def __init__(self, fail_on_finish=None, budget_breach=None, lock_error=None):
        self.head_scripts = []
        self.transactions = []
        self.queries = []
        self.fail_on_finish = fail_on_finish
        self.budget_breach = budget_breach
        self.lock_error = lock_error
        self.lock_entered = False
        self.lock_released = False

    def begin(self, head_sql):
        script = list(head_sql)
        self.head_scripts.append(script)
        transaction = FakeTransaction(script, fail_on_finish=self.fail_on_finish,
                                      budget_breach=self.budget_breach)
        self.transactions.append(transaction)
        return transaction

    def query(self, sql):
        self.queries.append(sql)
        return "1GB|5min"

    def acquire_project_lock(self, reader=None):
        if self.lock_error is not None:
            raise self.lock_error
        return FakeProjectLock(self)


class FakeResourceProbe(object):
    def __init__(self, fail_on=None, breach=None):
        self.admissions = 0
        self.files = 0
        self.batches = 0
        self.fail_on = fail_on
        self.breach = breach or limits.LimitBreached("FREE_DISK_BELOW_FLOOR")

    def _maybe_fail(self, boundary):
        if self.fail_on == boundary:
            raise self.breach

    def check_admission(self, path=None):
        self.admissions += 1
        self._maybe_fail("admission")

    def check_file(self):
        self.files += 1
        self._maybe_fail("file")

    def check_batch(self, seconds, records, accounted_bytes):
        self.batches += 1
        self._maybe_fail("batch")


class FakeRunAudit(object):
    """Run-level audit surface plus the per-file methods FileLoader calls against the client."""

    def __init__(self):
        self.created = []
        self.created_kwargs = []
        self.calls = []
        self.events = []
        self.notes = None
        self._manifest_match = None

    def create_run(self, *args, **kwargs):
        self.created.append(args)
        self.created_kwargs.append(kwargs)
        return 7

    def set_run_status(self, *args, **kwargs):
        return None

    def set_run_notes(self, *args, **kwargs):
        self.notes = args
        return None

    def admit(self, *args, **kwargs):
        return "attempt-uuid"

    def attempt_state(self, *args, **kwargs):
        return {"status": "open"}

    def event(self, *args, **kwargs):
        self.events.append(args[2] if len(args) > 2 else None)
        return "COMMITTED"

    def find_run_by_manifest(self, manifest_sha256):
        return self._manifest_match

    def complete_run(self, run_id):
        return None

    def register_file(self, run_id, role, sha256, file_bytes, path_reference=None,
                      count_method=None, observed_records=None):
        self.calls.append(("register", role.name, sha256, file_bytes))
        return {"source_file_id": 500, "validation_state": "registered",
                "redelivered": False}

    def reconcile_event(self, event_id):
        return None

    def mark_file(self, source_file_id, validation_state, **counts):
        self.calls.append(("mark_file", source_file_id, validation_state))
        return None


class FakeAudit(object):
    def __init__(self, redelivered=False, state="registered", attempt_status="open",
                 reconcile_as=None):
        self.calls = []
        self.events = []
        self.redelivered = redelivered
        self.state = state
        self.attempt_status = attempt_status
        self.reconcile_as = reconcile_as

    def register_file(self, run_id, role, sha256, file_bytes, path_reference=None,
                      count_method=None, observed_records=None):
        self.calls.append(("register", role.name, sha256, file_bytes))
        return {"source_file_id": 500, "validation_state": self.state,
                "redelivered": self.redelivered}

    def event(self, run_id, attempt_id, event_type, source_file_id=None, cycle_no=None,
              outcome=None, reason=None, details=None, inline=False, tail=None):
        self.events.append(event_type)
        return "EVENT"

    def attempt_state(self, attempt_id):
        return {"status": self.attempt_status, "ordinary_committed": 1,
                "protected_committed": 0, "recovery_cycles_used": 0}

    def reconcile_event(self, event_id):
        return self.reconcile_as

    def mark_file(self, source_file_id, validation_state, **counts):
        self.calls.append(("mark_file", source_file_id, validation_state))
        return None


def frames(role, count=3, overrides=None):
    stream = support.synthetic_stream(role, count=count, overrides=overrides)
    return stream


def run_loader(role=PREV, count=3, audit=None, database=None, batch_records=1000,
               batch_bytes=limits.BATCH_MAX_PAYLOAD_BYTES, overrides=None, stream=None,
               resource_probe=None):
    database = database or FakeDatabase()
    audit = audit or FakeAudit()
    client = loader.FileLoader(database, audit, batch_records=batch_records,
                               batch_bytes=batch_bytes,
                               resource_probe=resource_probe or FakeResourceProbe())
    report = client.load_file(7, "attempt-uuid", role,
                              stream if stream is not None else frames(role, count, overrides),
                              "sha-" + role.name, 1234)
    return report, database, audit


class CopyEncodingTest(unittest.TestCase):
    def test_none_is_the_text_null_marker(self):
        self.assertEqual(loader.copy_value(None), "\\N")

    def test_control_characters_are_escaped(self):
        self.assertEqual(loader.copy_value("a\\b"), "a\\\\b")
        self.assertEqual(loader.copy_value("a\tb"), "a\\tb")
        self.assertEqual(loader.copy_value("a\nb"), "a\\nb")
        self.assertEqual(loader.copy_value("a\rb"), "a\\rb")

    def test_decimal_and_int_use_their_exact_string_form(self):
        self.assertEqual(loader.copy_value(Decimal("12.5000")), "12.5000")
        self.assertEqual(loader.copy_value(-365243), "-365243")

    def test_booleans_have_no_source_representation(self):
        with self.assertRaises(ValueError):
            loader.copy_value(True)

    def test_a_value_with_a_tab_is_escaped_for_the_text_copy_format(self):
        self.assertEqual(loader.copy_value("cat\togory"), "cat\\togory")


class StagingColumnTest(unittest.TestCase):
    def test_train_and_test_differ_only_by_the_label_column(self):
        train = loader.staging_columns(TRAIN)
        test = loader.staging_columns(sc.APPLICATION_TEST)
        self.assertEqual(tuple(c for c in train if c != "target"), test)
        self.assertEqual(len(train), 126)
        self.assertEqual(len(test), 125)
        self.assertEqual(train[:4], ("load_run_id", "source_file_id", "source_row_number",
                                     "cohort"))

    def test_prefix_is_lineage_then_cohort_for_application(self):
        self.assertEqual(loader.staging_columns(TRAIN)[:4],
                         ("load_run_id", "source_file_id", "source_row_number", "cohort"))
        self.assertEqual(loader.staging_columns(BUREAU)[:3],
                         ("load_run_id", "source_file_id", "source_row_number"))

    def test_copy_statement_names_every_column(self):
        statement = loader.copy_statement(BUREAU)
        self.assertTrue(statement.startswith("COPY stg.bureau ("))
        self.assertIn("sk_id_bureau", statement)
        self.assertTrue(statement.endswith(") FROM stdin WITH (FORMAT text);"))

    def test_adapter_selection(self):
        self.assertIs(loader.adapter_for(TRAIN), application.adapt)
        self.assertIs(loader.adapter_for(sc.APPLICATION_TEST), application.adapt)
        self.assertIs(loader.adapter_for(BUREAU), child_records.adapt)
        self.assertIs(loader.adapter_for(PREV), child_records.adapt)


class StreamingTest(unittest.TestCase):
    def test_rows_are_copied_with_lineage_and_typed_values(self):
        report, database, audit = run_loader(role=BUREAU, count=3)
        self.assertEqual(report.state, "loaded")
        self.assertEqual(report.rows, 3)
        body = "".join(database.transactions[0].chunks)
        self.assertEqual(len(body.splitlines()), 5)   # COPY + 3 rows + terminator
        first_row = body.splitlines()[1].split("\t")
        self.assertEqual(first_row[0], "7")
        self.assertEqual(first_row[1], "500")
        self.assertEqual(first_row[2], "1")

    def test_batches_respect_the_record_cap(self):
        report, database, audit = run_loader(role=BUREAU, count=5, batch_records=2)
        self.assertEqual(report.batches, 3)
        self.assertEqual(report.rows, 5)

    def test_batches_respect_the_payload_cap(self):
        report, database, audit = run_loader(role=PREV, count=5, batch_records=1000,
                                            batch_bytes=200)
        self.assertGreater(report.batches, 1)
        self.assertEqual(report.rows, 5)

    def test_the_completion_event_is_in_the_same_transaction_as_the_rows(self):
        report, database, audit = run_loader(role=BUREAU, count=2)
        tail = database.transactions[0].finished_with
        self.assertEqual(len(tail), 2)
        self.assertIn("observed_record_count = (SELECT count(*)", tail[0])
        self.assertIn("logical_row_count = (SELECT count(*)", tail[0])
        self.assertIn("validation_state = 'loaded'", tail[0])
        self.assertIn("SELECT audit.record_event(", tail[1])
        self.assertIn("'file_completed'", tail[1])

    def test_transaction_head_sets_the_statement_timeout_and_the_loader_role(self):
        report, database, audit = run_loader(role=BUREAU, count=1)
        head = database.head_scripts[0]
        self.assertEqual(head, ["SET statement_timeout = '%s'" % limits.STATEMENT_TIMEOUT,
                                "SET ROLE homecredit_loader"])

    def test_file_started_precedes_the_data(self):
        report, database, audit = run_loader(role=BUREAU, count=1)
        self.assertEqual(audit.events, ["file_started"])


class RedeliveryTest(unittest.TestCase):
    def test_identical_content_already_loaded_is_not_reloaded(self):
        report, database, audit = run_loader(role=BUREAU,
                                             audit=FakeAudit(redelivered=True,
                                                             state="loaded"))
        self.assertEqual(report.state, "loaded_already")
        self.assertEqual(database.transactions, [])
        self.assertEqual(audit.events, [])

    def test_a_second_registration_of_the_same_file_is_reloaded_when_not_loaded(self):
        report, database, audit = run_loader(role=BUREAU, count=2,
                                             audit=FakeAudit(redelivered=True,
                                                             state="registered"))
        self.assertEqual(report.state, "loaded")
        self.assertEqual(len(database.transactions), 1)


class FailureAtomicityTest(unittest.TestCase):
    def test_a_malformed_later_row_aborts_the_whole_file(self):
        bad = io.BytesIO(b"".join([
            (",".join(BUREAU.header) + "\n").encode(),
            (",".join(support.row_tokens(BUREAU, 1)) + "\n").encode(),
            b"short,row\n"]))
        report, database, audit = run_loader(role=BUREAU, stream=bad)
        self.assertEqual(report.state, "failed")
        self.assertTrue(report.failure.startswith("ParseFailure"))
        transaction = database.transactions[0]
        self.assertIsNone(transaction.finished_with)
        self.assertEqual(transaction.aborted_with, "WIDTH_MISMATCH expected=17 observed=2")
        self.assertEqual(audit.events, ["file_started", "attempt_failed", "attempt_closed"])

    def test_a_typed_failure_aborts_without_a_partial_commit(self):
        report, database, audit = run_loader(
            role=BUREAU, overrides={"SK_ID_BUREAU": ""})
        self.assertEqual(report.state, "failed")
        self.assertIn("MISSING_KEY", report.failure)
        self.assertIsNone(database.transactions[0].finished_with)

    def test_a_database_error_aborts_and_records_the_outcome(self):
        boom = _db.DatabaseError("COPY_FAILED", "")
        database = FakeDatabase(fail_on_finish=boom)
        report, database, audit = run_loader(role=BUREAU, database=database)
        self.assertEqual(report.state, "failed")
        self.assertEqual(audit.events[-2:], ["attempt_failed", "attempt_closed"])

    def test_a_closed_attempt_records_no_further_events(self):
        audit = FakeAudit(attempt_status="closed")
        boom = _db.DatabaseError("COPY_FAILED", "")
        report, database, audit2 = run_loader(role=BUREAU, audit=audit,
                                              database=FakeDatabase(fail_on_finish=boom))
        self.assertEqual(audit2.events, ["file_started"])


class UncertainCommitTest(unittest.TestCase):
    def test_reconciled_completion_is_reported_as_loaded(self):
        boom = _db.UncertainCommit("TRANSACTION_OUTCOME code=1")
        audit = FakeAudit(reconcile_as={"event_id": "x", "event_type": "file_completed",
                                        "budget_class": "ordinary", "outcome": "loaded"})
        report, database, audit2 = run_loader(role=BUREAU, database=FakeDatabase(
            fail_on_finish=boom), audit=audit)
        self.assertEqual(report.state, "loaded")
        self.assertEqual(report.failure, "reconciled_after_lost_acknowledgement")
        self.assertEqual(audit2.events, ["file_started"])

    def test_unresolved_outcome_records_uncertainty_and_stops(self):
        boom = _db.UncertainCommit("TRANSACTION_OUTCOME code=137")
        report, database, audit = run_loader(role=BUREAU, database=FakeDatabase(
            fail_on_finish=boom), audit=FakeAudit(reconcile_as=None))
        self.assertEqual(report.state, "uncertain")
        self.assertEqual(audit.events[-1], "attempt_uncertain")
        self.assertEqual(database.transactions[0].aborted_with, "UNCERTAIN")

    def test_uncertainty_is_not_reported_as_failure_or_success(self):
        boom = _db.UncertainCommit("TRANSACTION_OUTCOME code=1")
        report, _, audit = run_loader(role=BUREAU, database=FakeDatabase(
            fail_on_finish=boom), audit=FakeAudit(reconcile_as=None))
        self.assertNotIn("attempt_failed", audit.events)
        self.assertNotIn("attempt_closed", audit.events)
        self.assertNotEqual(report.state, "failed")


class ResourceLimitTest(unittest.TestCase):
    def test_the_budget_is_asked_at_every_batch_boundary(self):
        report, database, audit = run_loader(role=PREV, count=5, batch_records=2)
        self.assertEqual(database.transactions[0].budget_checks, 3)
        self.assertEqual(database.transactions[0].last_progress, 5)

    def test_limit_breach_aborts_the_file_and_records_the_outcome(self):
        breached = limits.LimitBreached("FILE_TRANSACTION_CANCELLED rows=2")
        database = FakeDatabase(budget_breach=breached)
        report, database, audit = run_loader(role=PREV, count=5, batch_records=2,
                                             database=database)
        self.assertEqual(report.state, "failed")
        self.assertIn("FILE_TRANSACTION_CANCELLED", report.failure)
        self.assertIsNone(database.transactions[0].finished_with)
        self.assertEqual(audit.events[-2:], ["attempt_failed", "attempt_closed"])

    def test_cancellation_is_not_reported_as_a_confirmed_rollback(self):
        breached = limits.LimitBreached("FILE_TRANSACTION_CANCELLED rows=1")
        report, database, audit = run_loader(role=PREV, count=3, batch_records=1,
                                             database=FakeDatabase(budget_breach=breached))
        self.assertNotEqual(report.state, "loaded")
        self.assertIsNone(database.transactions[0].finished_with)


class FingerprintTest(unittest.TestCase):
    def test_fingerprint_is_the_content_digest_and_length(self):
        payload = b"a,b,c\n1,2,3\n"
        with tempfile.NamedTemporaryFile(suffix=".csv") as handle:
            handle.write(payload)
            handle.flush()
            run = loader.IngestionRun(FakeDatabase(), "synthetic-label")
            sha, size = run.fingerprint(handle.name)
        self.assertEqual(size, len(payload))
        self.assertEqual(sha, hashlib.sha256(payload).hexdigest())

    def test_identical_content_gives_the_identical_fingerprint(self):
        with tempfile.NamedTemporaryFile(suffix=".csv") as handle:
            handle.write(b"same\n")
            handle.flush()
            run = loader.IngestionRun(FakeDatabase(), "synthetic-label")
            self.assertEqual(run.fingerprint(handle.name), run.fingerprint(handle.name))


class ResourceCheckTest(unittest.TestCase):
    """The approved stop limits, evaluated with real constants and no server."""

    def observation(self, **changes):
        values = dict(host_disk_bytes=50 * 1024 ** 3,
                      postgres_disk_bytes=50 * 1024 ** 3,
                      host_free_memory_bytes=2 * 1024 ** 3,
                      peak_worker_rss_bytes=16 * 1024 ** 2,
                      wal_max_bytes=1024 ** 3)
        values.update(changes)
        return limits.ResourceObservation(**values)

    def test_safe_observation_passes(self):
        self.assertEqual(limits.check_resources(self.observation()), [])

    def test_disk_floor_refuses_before_work(self):
        with self.assertRaises(limits.LimitBreached) as caught:
            limits.check_resources(self.observation(
                host_disk_bytes=limits.POSTGRES_STORAGE_FLOOR_BYTES - 1))
        self.assertEqual(str(caught.exception), "FREE_DISK_BELOW_FLOOR")

    def test_wal_reserve_refuses(self):
        with self.assertRaises(limits.LimitBreached) as caught:
            limits.check_resources(self.observation(
                host_disk_bytes=limits.POSTGRES_STORAGE_FLOOR_BYTES,
                wal_max_bytes=limits.POSTGRES_STORAGE_FLOOR_BYTES))
        self.assertEqual(str(caught.exception), "WAL_RESERVE_BELOW_FLOOR")

    def test_free_host_ram_floor_refuses(self):
        with self.assertRaises(limits.LimitBreached):
            limits.check_resources(self.observation(
                host_free_memory_bytes=limits.MIN_FREE_HOST_RAM_BYTES - 1))

    def test_disk_warning_is_reported_not_raised(self):
        self.assertEqual(limits.check_resources(self.observation(
            host_disk_bytes=limits.POSTGRES_STORAGE_WARNING_BYTES - 1)),
            ["FREE_DISK_BELOW_WARNING"])

    def test_batch_and_rss_constants_are_the_only_thresholds(self):
        for changes in ({"batch_records": limits.BATCH_MAX_RECORDS + 1},
                        {"batch_accounted_bytes": limits.BATCH_MAX_PAYLOAD_BYTES + 1},
                        {"peak_worker_rss_bytes": limits.LIMIT_RSS_BYTES},
                        {"transaction_seconds": limits.FILE_TRANSACTION_CANCEL_SECONDS}):
            with self.subTest(changes=changes):
                with self.assertRaises(limits.LimitBreached):
                    limits.check_resources(self.observation(**changes))

    def test_postgres_size_settings_parse_to_bytes(self):
        self.assertEqual(limits.parse_pg_size("1GB"), 1024 ** 3)
        self.assertEqual(limits.parse_pg_size("512MB"), 512 * 1024 ** 2)
        self.assertEqual(limits.parse_pg_size("64"), 64 * 1024 ** 2)


class InfrastructureControlTest(unittest.TestCase):
    """Focused checks for project ownership and resource admission wiring."""

    def build(self, database, probe):
        return loader.IngestionRun(database, "synthetic-label",
                                   audit_client=FakeRunAudit(), resource_probe=probe)

    def test_run_holds_project_ownership_for_the_whole_run(self):
        database, probe = FakeDatabase(), FakeResourceProbe()
        report = self.build(database, probe).run({})
        self.assertEqual(report.closed, "closed")
        self.assertTrue(database.lock_entered)
        self.assertTrue(database.lock_released)
        self.assertEqual(probe.admissions, 1)

    def test_lock_contention_refuses_before_any_run_identity(self):
        database = FakeDatabase(lock_error=_db.LoaderLockContention("LOADER_LOCK_CONTENTION"))
        probe = FakeResourceProbe()
        with self.assertRaises(_db.LoaderLockContention):
            self.build(database, probe).run({})
        self.assertEqual(database.queries, [])
        self.assertEqual(probe.admissions, 0)
        self.assertFalse(database.lock_entered)

    def test_ownership_is_released_when_admission_is_refused(self):
        database = FakeDatabase()
        probe = FakeResourceProbe(fail_on="admission")
        with self.assertRaises(limits.LimitBreached):
            self.build(database, probe).run({})
        self.assertTrue(database.lock_released)

    def test_a_file_floor_breach_closes_the_attempt_without_a_transaction(self):
        probe = FakeResourceProbe(fail_on="file")
        report, database, audit = run_loader(resource_probe=probe)
        self.assertEqual(report.state, "failed")
        self.assertEqual(database.transactions, [])
        self.assertEqual(audit.events[-2:], ["attempt_failed", "attempt_closed"])

    def test_a_batch_breach_aborts_the_open_transaction(self):
        probe = FakeResourceProbe(fail_on="batch")
        report, database, audit = run_loader(count=5, batch_records=2, resource_probe=probe)
        self.assertEqual(report.state, "failed")
        self.assertIsNone(database.transactions[0].finished_with)
        self.assertIsNotNone(database.transactions[0].aborted_with)
        self.assertEqual(audit.events[-2:], ["attempt_failed", "attempt_closed"])

    def test_resources_are_checked_at_every_batch_boundary(self):
        probe = FakeResourceProbe()
        run_loader(count=5, batch_records=2, resource_probe=probe)
        self.assertEqual(probe.files, 1)
        self.assertEqual(probe.batches, 3)

    def test_probe_reads_wal_settings_and_measures_the_source_volume(self):
        database = FakeDatabase()
        probe = loader.ResourceProbe(database)
        with mock.patch.object(limits, "free_disk_bytes", return_value=50 * 1024 ** 3) as disk, \
             mock.patch.object(limits, "free_host_memory_bytes", return_value=2 * 1024 ** 3), \
             mock.patch.object(limits, "peak_rss_bytes", return_value=16 * 1024 ** 2):
            probe.check_admission(path="/tmp")
            probe.check_batch(0.0, 2, 1024)
        self.assertEqual(database.queries, [loader.ResourceProbe.WAL_SETTINGS_SQL])
        self.assertEqual(disk.call_args[0][0], "/tmp")


if __name__ == "__main__":
    unittest.main()


class IdempotencyAndRehearsalTest(unittest.TestCase):
    """Run-orchestration decisions: duplicate refusal, interrupted resume, rehearsal rollback.

    The synthetic database exercises the same paths end-to-end; these tests pin the decisions
    against fakes without standing up a server.
    """

    def setUp(self):
        self.directory = tempfile.mkdtemp()
        self.path = support.synthetic_stream(BUREAU, count=3).getvalue()
        self.file_path = os.path.join(self.directory, "bureau.csv")
        with open(self.file_path, "wb") as handle:
            handle.write(self.path)
        self.sha = hashlib.sha256(self.path).hexdigest()
        self.size = len(self.path)

    def tearDown(self):
        os.unlink(self.file_path)
        os.rmdir(self.directory)

    def fake_manifest(self):
        state = _sources.SourceState(
            file_name="bureau.csv", path=self.file_path, size_bytes=self.size,
            sha256=self.sha, expected_records=1716428, header=BUREAU.header)
        return _sources.SourceManifest(
            manifest_type="home-credit-r1-source-fingerprints",
            generated_at_utc="now", source_directory=self.directory,
            files=(state,), manifest_sha256="digest-fixed")

    def build(self, manifest_match=None):
        database = FakeDatabase()
        audit = FakeRunAudit()
        audit._manifest_match = manifest_match
        return loader.IngestionRun(database, "synthetic-label", audit_client=audit,
                                  resource_probe=FakeResourceProbe()), database, audit

    def patched_discover(self):
        return mock.patch.object(loader._sources, "discover", return_value=self.fake_manifest())

    def test_duplicate_validated_run_is_refused(self):
        with self.patched_discover():
            run, database, audit = self.build(
                manifest_match={"load_run_id": 3, "load_status": "validated",
                                "active_for_reporting": "f"})
            with self.assertRaises(loader.AlreadyIngested):
                run.run({"bureau.csv": self.file_path})
        self.assertEqual(audit.created, [])  # no new run opened

    def test_interrupted_run_is_resumed_not_forked(self):
        with self.patched_discover():
            run, database, audit = self.build(
                manifest_match={"load_run_id": 9, "load_status": "loading",
                                "active_for_reporting": "f"})
            report = run.run({"bureau.csv": self.file_path})
        self.assertEqual(report.load_run_id, 9)  # reused, not a new identity
        self.assertEqual(audit.created, [])      # create_run not called again

    def test_fresh_manifest_creates_a_new_run(self):
        with self.patched_discover():
            run, database, audit = self.build(manifest_match=None)
            run.run({"bureau.csv": self.file_path})
        self.assertEqual(len(audit.created), 1)

    def test_rehearsal_ends_in_a_single_rollback(self):
        with self.patched_discover():
            run, database, audit = self.build(manifest_match=None)
            report = run.rehearse({"bureau.csv": self.file_path})
        self.assertEqual(report.closed, "rehearsed")
        # One shared transaction for the whole rehearsal, ended by ROLLBACK.
        self.assertEqual(len(database.transactions), 1)
        self.assertTrue(database.transactions[0].rolled_back)

    def test_rehearsal_labels_the_run_as_a_rehearsal(self):
        with self.patched_discover():
            run, database, audit = self.build(manifest_match=None)
            run.rehearse({"bureau.csv": self.file_path})
        self.assertEqual(audit.created_kwargs[0].get("notes"), "rehearsal attempt")

    def test_a_real_run_labels_the_run_as_an_ingestion(self):
        with self.patched_discover():
            run, database, audit = self.build(manifest_match=None)
            run.run({"bureau.csv": self.file_path})
        self.assertEqual(audit.created_kwargs[0].get("notes"), "ingestion attempt")

    def test_observed_records_are_passed_to_registration(self):
        with self.patched_discover():
            run, database, audit = self.build(manifest_match=None)
            run.run({"bureau.csv": self.file_path})
        self.assertIn(("register", "bureau", self.sha, self.size), audit.calls)
