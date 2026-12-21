"""Contract tests for the four required R1 source roles.

Includes the only test in this suite that touches the real dataset, and it reads the first
physical line of each CSV and nothing more. Comparing the declared contract against the
actual header is required by the ingestion brief; it is not a data read, and no borrower
row is loaded, printed or reproduced here.
"""

from __future__ import annotations

import os
import unittest

from home_credit_analytics import source_contracts as sc

DATASET_DIR = os.environ.get("HCA_HEADER_DIR")


def read_first_line(path: str) -> bytes:
    """One byte at a time until the newline, so no data row is ever pulled into memory."""
    descriptor = os.open(path, os.O_RDONLY)
    try:
        line = bytearray()
        while True:
            byte = os.read(descriptor, 1)
            if byte == b"":
                return bytes(line)
            if byte == b"\n":
                return bytes(line)
            line += byte
    finally:
        os.close(descriptor)


class RegistryTest(unittest.TestCase):
    def test_exactly_four_roles_are_supported(self):
        self.assertEqual(
            sorted(sc.SOURCE_ROLES),
            ["application_test.csv", "application_train.csv", "bureau.csv",
             "previous_application.csv"])

    def test_column_counts_match_the_inventory(self):
        counts = {name: len(role.header) for name, role in sc.SOURCE_ROLES.items()}
        self.assertEqual(counts, {"application_train.csv": 122, "application_test.csv": 121,
                                  "previous_application.csv": 37, "bureau.csv": 17})

    def test_selection_rejects_unknown_missing_and_case_variants(self):
        for bad in ("application_train", "APPLICATION_TRAIN.csv", "previous_bureau.csv",
                    "posk_id.csv", "", None):
            with self.assertRaises(sc.UnsupportedSourceRole):
                sc.role_for(bad)

    def test_headers_have_no_duplicates_and_are_immutable_tuples(self):
        for role in sc.SOURCE_ROLES.values():
            self.assertIsInstance(role.header, tuple)
            self.assertEqual(len(role.header), len(set(role.header)), role.name)

    def test_application_columns_are_covered_by_types_exactly_once(self):
        for column in sc.APPLICATION_TRAIN.header:
            self.assertIn(column, sc.APPLICATION_TRAIN.column_types)
        self.assertEqual(len(sc.APPLICATION_TRAIN.column_types), 122)

    def test_child_type_maps_cover_their_headers(self):
        for role in (sc.PREVIOUS_APPLICATION, sc.BUREAU):
            self.assertEqual(set(role.column_types), set(role.header))


class TrainTestPairingTest(unittest.TestCase):
    def test_test_header_is_train_minus_target_in_the_same_order(self):
        train = sc.APPLICATION_TRAIN.header
        test = sc.APPLICATION_TEST_HEADER
        self.assertNotIn("TARGET", test)
        self.assertEqual(tuple(c for c in train if c != "TARGET"), test)

    def test_shared_columns_keep_their_relative_order(self):
        train = sc.APPLICATION_TRAIN.header
        test = sc.APPLICATION_TEST_HEADER
        # Removing TARGET shifts every later column left by exactly one and reorders none.
        target_at = train.index("TARGET")
        for index, column in enumerate(test):
            expected = train.index(column) - (1 if train.index(column) > target_at else 0)
            self.assertEqual(index, expected, column)

    def test_cohort_comes_from_the_role_not_from_a_column(self):
        self.assertEqual(sc.APPLICATION_TRAIN.cohort, "train")
        self.assertEqual(sc.APPLICATION_TEST.cohort, "test")
        self.assertEqual(sc.PREVIOUS_APPLICATION.cohort, "")

    def test_both_application_roles_write_one_table(self):
        self.assertEqual(sc.APPLICATION_TRAIN.table, sc.APPLICATION_TEST.table)
        self.assertEqual(sc.APPLICATION_TRAIN.table, "stg.application")


class GrainAndTypeTest(unittest.TestCase):
    def test_business_and_parent_keys(self):
        self.assertEqual(sc.APPLICATION_TRAIN.business_key, ("sk_id_curr",))
        self.assertEqual(sc.PREVIOUS_APPLICATION.business_key, ("sk_id_prev",))
        self.assertEqual(sc.PREVIOUS_APPLICATION.parent_key, ("sk_id_curr",))
        self.assertEqual(sc.BUREAU.business_key, ("sk_id_bureau",))
        self.assertEqual(sc.BUREAU.parent_key, ("sk_id_curr",))

    def test_numeric_is_deliberately_unconstrained(self):
        self.assertEqual(sc.APPLICATION_TRAIN.sql_type("AMT_INCOME_TOTAL"), sc.NUMERIC)
        self.assertEqual(sc.NUMERIC, "NUMERIC")
        self.assertNotIn("(", sc.NUMERIC)

    def test_day_and_sentinel_columns_keep_their_approved_types(self):
        self.assertEqual(sc.APPLICATION_TRAIN.sql_type("DAYS_REGISTRATION"), sc.NUMERIC)
        self.assertEqual(sc.APPLICATION_TRAIN.sql_type("DAYS_BIRTH"), sc.INTEGER)
        self.assertEqual(sc.APPLICATION_TRAIN.sql_type("DAYS_EMPLOYED"), sc.INTEGER)
        self.assertEqual(sc.APPLICATION_TRAIN.sql_type("CODE_GENDER"), sc.TEXT)

    def test_not_null_covers_keys_lineage_and_cohort_only(self):
        for role in sc.SOURCE_ROLES.values():
            nullable = set(role.sql_columns()) - set(role.not_null_columns())
            self.assertTrue(nullable, role.name)
            for column in role.not_null_columns():
                self.assertIn(column, list(sc.LINEAGE_COLUMNS) + list(role.business_key)
                              + ["cohort"], (role.name, column))

    def test_target_column_lowercases_source_names(self):
        self.assertEqual(sc.APPLICATION_TRAIN.target_column("AMT_ANNUITY"), "amt_annuity")
        self.assertEqual(sc.APPLICATION_TRAIN.sql_columns()[:2],
                         ("sk_id_curr", "target"))

    def test_audit_schedule_constants_are_the_approved_ones(self):
        self.assertEqual((sc.APPLICATION_TRAIN.ordinary_limit,
                          sc.APPLICATION_TRAIN.protected_limit,
                          sc.APPLICATION_TRAIN.cycle_allowance), (16, 5, 2))
        self.assertEqual(sc.REHEARSAL_LIMITS, (8, 3, 1))
        self.assertEqual(sc.CONTROL_LIMITS, (1, 2, 0))


@unittest.skipUnless(DATASET_DIR, "optional source headers require HCA_HEADER_DIR")
class RealHeaderComparisonTest(unittest.TestCase):
    """Compare the contract against the actual files, header line only."""

    @classmethod
    def setUpClass(cls):
        cls.present = {name: os.path.join(DATASET_DIR, name) for name in sc.SOURCE_ROLES}
        cls.available = {n: p for n, p in cls.present.items() if os.path.exists(p)}

    def test_contract_matches_the_files_that_exist(self):
        if not self.available:
            self.skipTest("dataset directory is not present; no header was read")
        self.assertEqual(sorted(self.available), sorted(sc.SOURCE_ROLES),
                         "a required file is missing, so the release is not complete")
        for filename, path in sorted(self.available.items()):
            with self.subTest(filename=filename):
                header = read_first_line(path).decode("utf-8").rstrip("\r\n").split(",")
                self.assertEqual(tuple(header), sc.role_for(filename).header)

    def test_test_file_header_has_no_target(self):
        path = self.available.get("application_test.csv")
        if path is None:
            self.skipTest("dataset directory is not present; no header was read")
        header = read_first_line(path).decode("utf-8").rstrip("\r\n").split(",")
        self.assertNotIn("TARGET", header)

    def test_the_real_files_themselves_show_the_cohort_relationship(self):
        """The two application headers are read independently and compared to each other.

        The contract pairs train and test by construction, so the contract cannot prove the
        relationship -- only the two files can. Every field before and after TARGET must keep
        its position, otherwise one shared staging column order would be a fiction.
        """
        train_path = self.available.get("application_train.csv")
        test_path = self.available.get("application_test.csv")
        if train_path is None or test_path is None:
            self.skipTest("dataset directory is not present; no header was read")
        train = read_first_line(train_path).decode("utf-8").rstrip("\r\n").split(",")
        test = read_first_line(test_path).decode("utf-8").rstrip("\r\n").split(",")
        self.assertEqual(len(train), 122)
        self.assertEqual(len(test), 121)
        self.assertEqual(train.count("TARGET"), 1)
        self.assertEqual(test.count("TARGET"), 0)
        target_at = train.index("TARGET")
        self.assertEqual(train[:target_at] + train[target_at + 1:], test,
                         "the test header is not the train header with TARGET removed, so the "
                         "two cohorts do not share one column order")
        self.assertEqual(train[0], "SK_ID_CURR")
        self.assertEqual(test[0], "SK_ID_CURR")
        self.assertEqual(len(set(test)), len(test), "a header name repeats")


class SourceNameFidelityTest(unittest.TestCase):
    """Names travel verbatim apart from case; nothing here "fixes" a source spelling."""

    def test_target_names_are_only_lowercased_source_names(self):
        for name in sorted(sc.SOURCE_ROLES):
            role = sc.role_for(name)
            self.assertEqual(role.sql_columns(), tuple(c.lower() for c in role.header))
            for column in role.header:
                self.assertEqual(role.target_column(column), column.lower())

    def test_a_corrected_spelling_is_never_introduced(self):
        """`AMT_RECIVABLE` is a credit_card_balance source typo with a real sibling column.

        It is not one of the four R1 inputs, so it must not appear here -- and neither may
        its silently corrected spelling, which would create a second name for one value.
        """
        for name in sorted(sc.SOURCE_ROLES):
            role = sc.role_for(name)
            self.assertNotIn("AMT_RECIVABLE", role.header)
            self.assertNotIn("amt_recivable", role.sql_columns())
            self.assertNotIn("amt_receivable", role.sql_columns())

    def test_deferred_and_supporting_files_are_not_selectable_roles(self):
        for filename in ("installments_payments.csv", "credit_card_balance.csv",
                         "POS_CASH_balance.csv", "bureau_balance.csv",
                         "previous_application_train.csv", "sample_submission.csv",
                         "HomeCredit_columns_description.csv"):
            with self.subTest(filename=filename):
                with self.assertRaises(sc.UnsupportedSourceRole):
                    sc.role_for(filename)

    def test_no_contract_assumes_a_unique_event_key(self):
        """Installment triples repeat in the source, so no R1 child may claim event uniqueness."""
        for role in (sc.PREVIOUS_APPLICATION, sc.BUREAU):
            self.assertEqual(len(role.business_key), 1)
            self.assertNotIn(role.business_key[0], role.parent_key,
                             "a parent key was used as the row identity")


if __name__ == "__main__":
    unittest.main()
