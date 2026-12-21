"""Train/test application adapter tests: types, cohort, target, raw retention, lineage."""

from __future__ import annotations

import unittest
from decimal import Decimal

import support
from home_credit_analytics import application, csv_reader, source_contracts as sc, values

TRAIN = sc.APPLICATION_TRAIN
TEST = sc.APPLICATION_TEST


def raw_for(role, tokens, ordinal=1, run_id=7, file_id=11):
    return csv_reader.RawRecord(role=role.name, load_run_id=run_id, source_file_id=file_id,
                                source_row_number=ordinal, fields=tuple(tokens))


def adapt(role, overrides=None, ordinal=1):
    return application.adapt(raw_for(role, support.row_tokens(role, ordinal, overrides),
                                     ordinal=ordinal), role)


class CohortAndTargetTest(unittest.TestCase):
    def test_train_label_zero_and_one(self):
        for token in ("0", "1"):
            record = adapt(TRAIN, {"TARGET": token})
            self.assertEqual((record.cohort, record.target), ("train", int(token)))
            self.assertEqual(record.typed["target"], int(token))

    def test_test_record_gets_a_null_target(self):
        record = adapt(TEST)
        self.assertEqual(record.cohort, "test")
        self.assertIsNone(record.target)
        self.assertIsNone(record.typed["target"])
        self.assertNotIn("TARGET", TEST.header)

    def test_cohort_is_written_from_the_role_not_from_a_column(self):
        self.assertEqual(adapt(TRAIN, {"TARGET": "1"}).typed["cohort"], "train")
        self.assertEqual(adapt(TEST).typed["cohort"], "test")

    def test_empty_train_target_is_refused_not_defaulted(self):
        with self.assertRaises(values.TypedFailure) as caught:
            adapt(TRAIN, {"TARGET": ""})
        self.assertEqual(caught.exception.reason, "TARGET_MISSING")

    def test_out_of_domain_train_target_is_refused(self):
        for token in ("2", "-1", "0.5", "yes"):
            with self.subTest(token=token):
                with self.assertRaises(values.TypedFailure):
                    adapt(TRAIN, {"TARGET": token})

    def test_integral_target_spelling_is_still_rejected_when_out_of_domain(self):
        with self.assertRaises(values.TypedFailure) as caught:
            adapt(TRAIN, {"TARGET": "2.0"})
        self.assertEqual(caught.exception.reason, "TARGET_DOMAIN")

    def test_exactly_integral_binary_spelling_is_accepted_as_the_same_label(self):
        self.assertEqual(adapt(TRAIN, {"TARGET": "1.0"}).target, 1)

    def test_nonzero_nonbinary_labels_are_refused(self):
        for token in ("3", "-1"):
            with self.subTest(token=token):
                with self.assertRaises(values.TypedFailure) as caught:
                    adapt(TRAIN, {"TARGET": token})
                self.assertEqual(caught.exception.reason, "TARGET_DOMAIN")

    def test_target_error_diagnostic_is_sanitised(self):
        with self.assertRaises(values.TypedFailure) as caught:
            adapt(TRAIN, {"TARGET": "SECRET-LABEL-9"})
        error = caught.exception
        self.assertEqual((error.role, error.column), ("application_train", "target"))
        self.assertIn(str(error.ordinal), str(error))
        self.assertNotIn("SECRET-LABEL-9", str(error))


class KeyAndNullabilityTest(unittest.TestCase):
    def test_missing_key_is_refused(self):
        with self.assertRaises(values.TypedFailure) as caught:
            adapt(TRAIN, {"SK_ID_CURR": ""})
        self.assertEqual(caught.exception.reason, "MISSING_KEY")
        self.assertEqual(caught.exception.column, "sk_id_curr")

    def test_whitespace_key_is_a_malformed_value_not_a_missing_one(self):
        with self.assertRaises(values.TypedFailure) as caught:
            adapt(TRAIN, {"SK_ID_CURR": "  "})
        self.assertEqual(caught.exception.reason, "NUMERIC_MALFORMED")

    def test_key_is_typed_as_bigint_integer(self):
        record = adapt(TRAIN, {"SK_ID_CURR": "100001"})
        self.assertEqual(record.sk_id_curr, 100001)
        self.assertIsInstance(record.typed["sk_id_curr"], int)

    def test_empty_non_key_feature_is_null_with_empty_raw_token(self):
        column = "AMT_ANNUITY"
        record = adapt(TRAIN, {column: ""})
        self.assertIsNone(record.typed[column.lower()])
        self.assertEqual(record.raw[TRAIN.header.index(column)], "")

    def test_every_non_key_non_target_column_is_nullable(self):
        empty = {column: "" for column in TRAIN.header
                 if column not in ("SK_ID_CURR", "TARGET")}
        record = adapt(TRAIN, empty)
        for column in empty:
            self.assertIsNone(record.typed[column.lower()], column)
        self.assertIn(record.target, (0, 1))


class TypeFidelityTest(unittest.TestCase):
    def test_money_is_exact_decimal(self):
        record = adapt(TRAIN, {"AMT_INCOME_TOTAL": "300000.0000000001"})
        self.assertEqual(record.typed["amt_income_total"], Decimal("300000.0000000001"))

    def test_integer_spelling_variants(self):
        record = adapt(TRAIN, {"DAYS_BIRTH": "-3652.0"})
        self.assertEqual(record.typed["days_birth"], -3652)

    def test_overflowing_integer_is_refused(self):
        with self.assertRaises(values.TypedFailure) as caught:
            adapt(TRAIN, {"CNT_CHILDREN": str(sc.INTEGER_RANGE[1] + 1)})
        self.assertEqual(caught.exception.reason, "INTEGER_OVERFLOW")
        self.assertEqual(caught.exception.column, "cnt_children")

    def test_malformed_numeric_is_refused_without_echoing_the_token(self):
        with self.assertRaises(values.TypedFailure) as caught:
            adapt(TRAIN, {"EXT_SOURCE_2": "0.0.0"})
        self.assertEqual(caught.exception.reason, "NUMERIC_MALFORMED")
        self.assertEqual(caught.exception.column, "ext_source_2")

    def test_typed_names_are_the_lowercased_source_names(self):
        record = adapt(TRAIN)
        for column in TRAIN.header:
            if column == "TARGET":
                continue
            self.assertIn(column.lower(), record.typed)


    def test_empty_na_and_zero_are_three_distinct_outcomes(self):
        """Section 7: empty is a missing field; XNA, XAP, Unknown and zero are values."""
        record = adapt(TRAIN, {"AMT_ANNUITY": "", "CODE_GENDER": "XNA",
                               "CNT_CHILDREN": "0", "OCCUPATION_TYPE": "Unknown"})
        self.assertIsNone(record.typed["amt_annuity"])
        self.assertEqual(record.raw[TRAIN.header.index("AMT_ANNUITY")], "")
        self.assertEqual(record.typed["code_gender"], "XNA")
        self.assertEqual(record.typed["cnt_children"], 0)
        self.assertEqual(record.typed["occupation_type"], "Unknown")

    def test_documented_financial_extremes_are_exact(self):
        """Section 7 maxima: income reaches 117,000,000 at scale 3; other money at scale 1."""
        record = adapt(TRAIN, {"AMT_INCOME_TOTAL": "117000000.000",
                               "AMT_CREDIT": "5178240.1", "AMT_GOODS_PRICE": "809100.0"})
        self.assertEqual(record.typed["amt_income_total"], Decimal("117000000.000"))
        self.assertEqual(record.typed["amt_income_total"].as_tuple().exponent, -3)
        self.assertEqual(record.typed["amt_credit"], Decimal("5178240.1"))
        self.assertEqual(record.typed["amt_goods_price"], Decimal("809100.0"))


class NoCleaningTest(unittest.TestCase):
    def test_sentinel_and_coded_tokens_are_retained(self):
        overrides = {"CODE_GENDER": "XNA", "NAME_CONTRACT_TYPE": "XAP",
                     "OCCUPATION_TYPE": "X", "ORGANIZATION_TYPE": "  padded  ",
                     "CNT_CHILDREN": "0", "AMT_CREDIT": "-1000.00",
                     "DAYS_EMPLOYED": "365243", "DAYS_REGISTRATION": "-1234.5"}
        record = adapt(TRAIN, overrides)
        self.assertEqual(record.typed["code_gender"], "XNA")
        self.assertEqual(record.typed["name_contract_type"], "XAP")
        self.assertEqual(record.typed["occupation_type"], "X")
        self.assertEqual(record.typed["organization_type"], "  padded  ")
        self.assertEqual(record.typed["cnt_children"], 0)
        self.assertEqual(record.typed["amt_credit"], Decimal("-1000.00"))
        self.assertEqual(record.typed["days_employed"], 365243)
        self.assertEqual(record.typed["days_registration"], Decimal("-1234.5"))

    def test_days_registration_stays_a_decimal_offset_not_a_date(self):
        record = adapt(TRAIN, {"DAYS_REGISTRATION": "-4548.35"})
        value = record.typed["days_registration"]
        self.assertIsInstance(value, Decimal)
        self.assertEqual(str(value), "-4548.35")

    def test_raw_tokens_are_available_alongside_typed_values(self):
        record = adapt(TRAIN, {"AMT_ANNUITY": "11234.0000"})
        index = TRAIN.header.index("AMT_ANNUITY")
        self.assertEqual(record.raw[index], "11234.0000")
        self.assertEqual(record.typed["amt_annuity"], Decimal("11234.0000"))

    def test_no_coded_domain_is_inferred_from_a_value_prefix(self):
        record = adapt(TRAIN, {"NAME_EDUCATION_TYPE": "AnythingAtAll"})
        self.assertEqual(record.typed["name_education_type"], "AnythingAtAll")


class LineageAndRoleTest(unittest.TestCase):
    def test_lineage_is_carried_into_the_typed_row(self):
        record = adapt(TRAIN, ordinal=101)
        self.assertEqual((record.typed["load_run_id"], record.typed["source_file_id"],
                          record.typed["source_row_number"]), (7, 11, 101))

    def test_child_roles_are_refused_by_the_application_adapter(self):
        for role in (sc.PREVIOUS_APPLICATION, sc.BUREAU):
            with self.assertRaises(values.TypedFailure) as caught:
                application.adapt(raw_for(role, support.row_tokens(role)), role)
            self.assertEqual(caught.exception.reason, "ADAPTER_ROLE_UNSUPPORTED")

    def test_wrong_width_is_refused(self):
        tokens = list(support.row_tokens(TRAIN))[:-1]
        with self.assertRaises(values.TypedFailure) as caught:
            application.adapt(raw_for(TRAIN, tokens), TRAIN)
        self.assertEqual(caught.exception.reason, "WIDTH_MISMATCH")

    def test_row_exposes_exactly_the_staging_source_columns(self):
        record = adapt(TRAIN)
        expected = set(column.lower() for column in TRAIN.header) | set(sc.LINEAGE_COLUMNS)
        self.assertEqual(set(record.row()), expected | {"cohort"})


if __name__ == "__main__":
    unittest.main()
