"""Reconciliation tests against a fake database: the ledger answers are scripted, so the
checks themselves -- not the server -- are what is exercised here."""

from __future__ import annotations

import unittest

from home_credit_analytics import reconciliation as _recon
from home_credit_analytics import source_contracts as sc


class FakeDatabase(object):
    """Returns scripted pipe-delimited rows for the reconciler's two SQL shapes."""

    def __init__(self, file_row, run_row):
        self._file = file_row
        self._run = run_row
        self.queries = []

    def query(self, sql):
        self.queries.append(sql)
        if "FROM audit.source_file" in sql:
            return self._file
        if "FROM audit.load_run" in sql:
            return self._run
        return ""


GOOD_FILE = "10|10|10|0|0|0|loaded|abc123|10|10|1|10|1|1"
GOOD_RUN = "validated|f|5|2026-01-01T00:00:00+00"


class ReconcileFileTest(unittest.TestCase):
    def test_a_clean_file_reconciles(self):
        db = FakeDatabase(GOOD_FILE, GOOD_RUN)
        result = _recon.Reconciler(db).reconcile_file(1, sc.BUREAU, 9, expected_records=None,
                                                     processed_records=None)
        self.assertTrue(result.ok, result.problems)
        self.assertEqual(result.staged_records, 10)
        self.assertEqual(result.validation_state, "loaded")

    def test_unexpected_rejects_are_flagged(self):
        db = FakeDatabase("10|10|10|2|0|0|loaded|abc123|10|10|1|10|1|1", GOOD_RUN)
        result = _recon.Reconciler(db).reconcile_file(1, sc.BUREAU, 9)
        self.assertFalse(result.ok)
        self.assertTrue(any("UNEXPECTED_REJECTS" in p for p in result.problems))

    def test_logical_and_staged_mismatch_is_flagged(self):
        db = FakeDatabase("10|9|9|0|0|0|loaded|abc123|10|10|1|10|1|1", GOOD_RUN)
        result = _recon.Reconciler(db).reconcile_file(1, sc.BUREAU, 9)
        self.assertFalse(result.ok)
        self.assertTrue(any("LOGICAL_MISMATCH" in p for p in result.problems))

    def test_duplicate_lineage_is_flagged(self):
        db = FakeDatabase("10|10|10|0|0|0|loaded|abc123|9|10|1|10|1|1", GOOD_RUN)
        result = _recon.Reconciler(db).reconcile_file(1, sc.BUREAU, 9)
        self.assertFalse(result.ok)
        self.assertTrue(any("DUPLICATE_LINEAGE" in p for p in result.problems))

    def test_missing_completion_evidence_is_flagged(self):
        db = FakeDatabase("10|10|10|0|0|0|loaded|abc123|10|10|1|10|0|0", GOOD_RUN)
        result = _recon.Reconciler(db).reconcile_file(1, sc.BUREAU, 9)
        self.assertFalse(result.ok)
        self.assertTrue(any("FILE_COMPLETED_EVIDENCE" in p for p in result.problems))


class ReconcileRunTest(unittest.TestCase):
    def test_validated_run_with_all_files_passes(self):
        db = FakeDatabase(GOOD_FILE, GOOD_RUN)
        reconciler = _recon.Reconciler(db)
        result = reconciler.reconcile_run(
            1, [(sc.BUREAU, 9, None, None)], expected_file_names=["bureau.csv"])
        reconciler.assert_complete(result)
        self.assertTrue(result.ok)

    def test_run_not_validated_is_refused(self):
        db = FakeDatabase(GOOD_FILE, "loading|f|5|2026-01-01T00:00:00+00")
        reconciler = _recon.Reconciler(db)
        result = reconciler.reconcile_run(1, [(sc.BUREAU, 9, None, None)])
        with self.assertRaises(_recon.ReconciliationError):
            reconciler.assert_complete(result)
        self.assertTrue(any("RUN_NOT_VALIDATED" in p for p in result.problems))

    def test_reporting_activation_is_refused(self):
        db = FakeDatabase(GOOD_FILE, "validated|t|5|2026-01-01T00:00:00+00")
        reconciler = _recon.Reconciler(db)
        result = reconciler.reconcile_run(1, [(sc.BUREAU, 9, None, None)])
        with self.assertRaises(_recon.ReconciliationError):
            reconciler.assert_complete(result)
        self.assertTrue(any("REPORTING_ACTIVATED" in p for p in result.problems))

    def test_missing_expected_file_is_flagged(self):
        db = FakeDatabase(GOOD_FILE, GOOD_RUN)
        reconciler = _recon.Reconciler(db)
        result = reconciler.reconcile_run(
            1, [(sc.BUREAU, 9, None, None)],
            expected_file_names=["bureau.csv", "application_train.csv"])
        with self.assertRaises(_recon.ReconciliationError):
            reconciler.assert_complete(result)
        self.assertTrue(any("MISSING_FILES" in p for p in result.problems))


if __name__ == "__main__":
    unittest.main()
