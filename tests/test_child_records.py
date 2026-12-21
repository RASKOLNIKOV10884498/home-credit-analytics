"""Typed child adapter tests for previous_application and bureau."""

from __future__ import annotations

import unittest
from decimal import Decimal

import support
from home_credit_analytics import child_records, csv_reader, source_contracts as sc, values

PREV = sc.PREVIOUS_APPLICATION
BUREAU = sc.BUREAU


def raw_for(role, tokens, ordinal=1):
    return csv_reader.RawRecord(role=role.name, load_run_id=7, source_file_id=11,
                                source_row_number=ordinal, fields=tuple(tokens))


def adapt(role, overrides=None):
    return child_records.adapt(raw_for(role, support.row_tokens(role, 1, overrides)), role)


class ChildAdapterTest(unittest.TestCase):
    def test_keys_and_parent_reference_are_typed(self):
        record = adapt(PREV, {"SK_ID_PREV": "1234567890123", "SK_ID_CURR": "100001"})
        self.assertEqual((record.business_key, record.parent_key),
                         (1234567890123, 100001))
        self.assertEqual(record.typed["sk_id_prev"], 1234567890123)

    def test_bureau_grain(self):
        record = adapt(BUREAU, {"SK_ID_BUREAU": "5000001", "SK_ID_CURR": "100002"})
        self.assertEqual(record.business_key, 5000001)
        self.assertEqual(record.parent_key, 100002)
        self.assertEqual(record.role, "bureau")

    def test_empty_business_key_is_refused(self):
        for role, column in ((PREV, "SK_ID_PREV"), (BUREAU, "SK_ID_BUREAU")):
            with self.assertRaises(values.TypedFailure) as caught:
                adapt(role, {column: ""})
            self.assertEqual(caught.exception.reason, "MISSING_KEY")
            self.assertEqual(caught.exception.column, column.lower())

    def test_missing_parent_reference_is_refused_with_lineage(self):
        for role, column in ((PREV, "SK_ID_CURR"), (BUREAU, "SK_ID_CURR")):
            with self.assertRaises(values.TypedFailure) as caught:
                adapt(role, {column: ""})
            error = caught.exception
            self.assertEqual(error.reason, "MISSING_PARENT_REFERENCE")
            self.assertEqual((error.role, error.ordinal), (role.name, 1))

    def test_nullable_attributes_become_null(self):
        record = adapt(PREV, {"AMT_APPLICATION": "", "NFLAG_INSURED_ON_APPROVAL": ""})
        self.assertIsNone(record.typed["amt_application"])
        self.assertIsNone(record.typed["nflag_insured_on_approval"])
        self.assertEqual(record.raw[PREV.header.index("AMT_APPLICATION")], "")

    def test_money_is_exact_and_dates_are_not_invented(self):
        record = adapt(BUREAU, {"AMT_CREDIT_SUM": "1234567.8900",
                               "DAYS_CREDIT_UPDATE": "-274.0"})
        self.assertEqual(record.typed["amt_credit_sum"], Decimal("1234567.8900"))
        self.assertEqual(record.typed["days_credit_update"], -274)

    def test_text_coded_values_are_retained(self):
        record = adapt(BUREAU, {"CREDIT_ACTIVE": "XNA", "CREDIT_CURRENCY": "currency 1",
                                "CREDIT_TYPE": "  unknown  "})
        self.assertEqual(record.typed["credit_active"], "XNA")
        self.assertEqual(record.typed["credit_currency"], "currency 1")
        self.assertEqual(record.typed["credit_type"], "  unknown  ")

    def test_overflow_and_fractional_integers_are_refused(self):
        with self.assertRaises(values.TypedFailure) as caught:
            adapt(PREV, {"HOUR_APPR_PROCESS_START": str(sc.SMALLINT_RANGE[1] + 1)})
        self.assertEqual(caught.exception.reason, "INTEGER_OVERFLOW")
        with self.assertRaises(values.TypedFailure) as caught:
            adapt(BUREAU, {"CNT_CREDIT_PROLONG": "1.5"})
        self.assertEqual(caught.exception.reason, "INTEGER_FRACTIONAL")

    def test_lineage_is_carried_into_the_typed_row(self):
        record = child_records.adapt(raw_for(PREV, support.row_tokens(PREV), ordinal=88),
                                     PREV)
        self.assertEqual((record.typed["load_run_id"], record.typed["source_file_id"],
                          record.typed["source_row_number"]), (7, 11, 88))

    def test_typed_row_has_no_cohort_or_target(self):
        for role in (PREV, BUREAU):
            columns = set(adapt(role).row())
            self.assertNotIn("cohort", columns)
            self.assertNotIn("target", columns)
            self.assertEqual(columns,
                             set(c.lower() for c in role.header) | set(sc.LINEAGE_COLUMNS))

    def test_application_roles_are_refused_by_the_child_adapter(self):
        for role in (sc.APPLICATION_TRAIN, sc.APPLICATION_TEST):
            with self.assertRaises(values.TypedFailure) as caught:
                child_records.adapt(raw_for(role, support.row_tokens(role)), role)
            self.assertEqual(caught.exception.reason, "ADAPTER_ROLE_UNSUPPORTED")

    def test_diagnostic_never_echoes_the_failing_token(self):
        secret = "9.9.9-SECRET"
        with self.assertRaises(values.TypedFailure) as caught:
            adapt(BUREAU, {"AMT_CREDIT_SUM": secret})
        self.assertEqual(caught.exception.reason, "NUMERIC_MALFORMED")
        self.assertNotIn(secret, str(caught.exception))

    def test_wrong_width_is_refused(self):
        tokens = list(support.row_tokens(BUREAU))[:-1]
        with self.assertRaises(values.TypedFailure) as caught:
            child_records.adapt(raw_for(BUREAU, tokens), BUREAU)
        self.assertEqual(caught.exception.reason, "WIDTH_MISMATCH")


class InventoryExceptionTest(unittest.TestCase):
    """The measured extremes recorded in DATASET_INVENTORY.md section 7.

    Each token below is a documented aggregate observation -- a maximum literal scale, a
    documented minimum value, or a documented sentinel count -- not a borrower row. Every
    other field in the fixture still comes from the contract generator.
    """

    @staticmethod
    def scale(token):
        return len(token.split(".")[1]) if "." in token else 0

    def test_bureau_debt_reaches_scale_thirteen(self):
        token = "-4705600.1234567890123"
        record = adapt(BUREAU, {"AMT_CREDIT_SUM_DEBT": token})
        value = record.typed["amt_credit_sum_debt"]
        self.assertEqual(value, Decimal(token))
        self.assertEqual(value.as_tuple().exponent, -self.scale(token))
        self.assertEqual(record.raw[BUREAU.header.index("AMT_CREDIT_SUM_DEBT")], token)

    def test_documented_bureau_minimum_is_retained(self):
        record = adapt(BUREAU, {"AMT_CREDIT_SUM_DEBT": "-4705600.32"})
        self.assertEqual(record.typed["amt_credit_sum_debt"], Decimal("-4705600.32"))

    def test_bureau_limit_and_annuity_scales_are_not_flattened(self):
        limit = "-586406.115000000000"
        annuity = "12960.12345678901"
        record = adapt(BUREAU, {"AMT_CREDIT_SUM_LIMIT": limit, "AMT_ANNUITY": annuity})
        self.assertEqual(record.typed["amt_credit_sum_limit"].as_tuple().exponent,
                         -self.scale(limit))
        self.assertEqual(record.typed["amt_annuity"].as_tuple().exponent,
                         -self.scale(annuity))

    def test_previous_down_payment_rate_scale_twentythree(self):
        token = "-0.000014978763414307847"
        record = adapt(PREV, {"RATE_DOWN_PAYMENT": token})
        value = record.typed["rate_down_payment"]
        self.assertEqual(value, Decimal(token))
        self.assertEqual(value.as_tuple().exponent, -self.scale(token))

    def test_previous_negative_down_payment_is_not_clipped(self):
        record = adapt(PREV, {"AMT_DOWN_PAYMENT": "-0.9"})
        self.assertEqual(record.typed["amt_down_payment"], Decimal("-0.9"))

    def test_documented_sentinels_survive_in_every_previous_day_column(self):
        day_columns = ("DAYS_FIRST_DRAWING", "DAYS_FIRST_DUE", "DAYS_LAST_DUE_1ST_VERSION",
                       "DAYS_LAST_DUE", "DAYS_TERMINATION")
        for column in day_columns:
            with self.subTest(column=column):
                record = adapt(PREV, {column: "365243"})
                self.assertEqual(record.typed[column.lower()], 365243)
                self.assertIsNotNone(record.typed[column.lower()])

    def test_day_offsets_keep_their_documented_extremes(self):
        record = adapt(BUREAU, {"DAYS_CREDIT_ENDDATE": "31199",
                                "DAYS_CREDIT_UPDATE": "-41947",
                                "DAYS_ENDDATE_FACT": "-42023"})
        self.assertEqual(record.typed["days_credit_enddate"], 31199)
        self.assertEqual(record.typed["days_credit_update"], -41947)
        self.assertEqual(record.typed["days_enddate_fact"], -42023)

    def test_seller_place_area_minus_one_is_a_value_not_missingness(self):
        record = adapt(PREV, {"SELLERPLACE_AREA": "-1"})
        self.assertEqual(record.typed["sellerplace_area"], -1)

    def test_recoded_currencies_are_source_strings(self):
        for code in ("currency 1", "currency 2", "currency 3", "currency 4"):
            with self.subTest(code=code):
                record = adapt(BUREAU, {"CREDIT_CURRENCY": code})
                self.assertEqual(record.typed["credit_currency"], code)

    def test_repeated_parent_keys_are_not_deduplicated(self):
        """One current ID legitimately has up to 116 bureau rows; none may collapse."""
        rows = [child_records.adapt(raw_for(BUREAU, support.row_tokens(
                    BUREAU, ordinal, {"SK_ID_CURR": "100001"}), ordinal), BUREAU)
                for ordinal in (1, 2, 3)]
        self.assertEqual({row.parent_key for row in rows}, {100001})
        self.assertEqual([row.typed["source_row_number"] for row in rows], [1, 2, 3])
        self.assertEqual(len({row.business_key for row in rows}), 3,
                         "distinct source rows collapsed into one")


if __name__ == "__main__":
    unittest.main()
