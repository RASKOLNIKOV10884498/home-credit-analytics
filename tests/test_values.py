"""Exact token conversion tests: decimals, integers, NULL and no-cleaning rules."""

from __future__ import annotations

import unittest
from decimal import Decimal

from home_credit_analytics import source_contracts as sc, values


class DecimalTokenTest(unittest.TestCase):
    def test_high_scale_money_keeps_every_digit(self):
        token = "1234567.8912345678901234567890123456789"
        self.assertEqual(values.to_decimal(token), Decimal(token))

    def test_exponent_forms_are_exact(self):
        self.assertEqual(values.to_decimal("1.5e3"), Decimal("1500.0"))
        self.assertEqual(values.to_decimal("1E+2"), Decimal("1E+2"))
        self.assertEqual(values.to_decimal("-2.5e-3"), Decimal("-0.0025"))

    def test_trailing_zeros_are_not_normalised_away(self):
        self.assertEqual(str(values.to_decimal("3.500")), "3.500")

    def test_leading_dot_and_signed_forms(self):
        self.assertEqual(values.to_decimal(".5"), Decimal("0.5"))
        self.assertEqual(values.to_decimal("+7"), Decimal("7"))

    def test_no_binary_float_is_involved(self):
        self.assertEqual(values.to_decimal("0.1"), Decimal("0.1"))
        self.assertNotIsInstance(values.to_decimal("0.1"), float)

    def test_nan_and_infinity_are_rejected(self):
        for token in ("NaN", "nan", "sNaN", "Infinity", "-Infinity", "+Infinity"):
            with self.subTest(token=token):
                with self.assertRaises(values.TypedFailure) as caught:
                    values.to_decimal(token)
                self.assertEqual(caught.exception.reason, "NUMERIC_MALFORMED")

    def test_malformed_tokens_are_rejected(self):
        for token in ("1,2", "1..2", "1 2", "abc", "1-2", "--1", "1e", "0x10", "  ", "'1'"):
            with self.subTest(token=token):
                with self.assertRaises(values.TypedFailure) as caught:
                    values.to_decimal(token)
                self.assertEqual(caught.exception.reason, "NUMERIC_MALFORMED")


class IntegerTokenTest(unittest.TestCase):
    def test_integral_and_exponent_forms_convert(self):
        for token in ("3", "3.0", "3e0", "3.00", "30e-1"):
            with self.subTest(token=token):
                self.assertEqual(values.to_integer(token, sc.INTEGER), 3)

    def test_negative_values_are_valid(self):
        self.assertEqual(values.to_integer("-36524", sc.INTEGER), -36524)

    def test_fractional_values_are_rejected(self):
        for token in ("3.5", "1e-1", "0.0001"):
            with self.subTest(token=token):
                with self.assertRaises(values.TypedFailure) as caught:
                    values.to_integer(token, sc.INTEGER)
                self.assertEqual(caught.exception.reason, "INTEGER_FRACTIONAL")

    def test_signed_smallint_bounds(self):
        low, high = sc.SMALLINT_RANGE
        self.assertEqual(values.to_integer(str(high), sc.SMALLINT), high)
        self.assertEqual(values.to_integer(str(low), sc.SMALLINT), low)
        for token in (str(high + 1), str(low - 1)):
            with self.subTest(token=token):
                with self.assertRaises(values.TypedFailure) as caught:
                    values.to_integer(token, sc.SMALLINT)
                self.assertEqual(caught.exception.reason, "INTEGER_OVERFLOW")

    def test_signed_integer_and_bigint_bounds(self):
        for sql_type, (low, high) in ((sc.INTEGER, sc.INTEGER_RANGE),
                                      (sc.BIGINT, sc.BIGINT_RANGE)):
            self.assertEqual(values.to_integer(str(low), sql_type), low)
            self.assertEqual(values.to_integer(str(high), sql_type), high)
            with self.assertRaises(values.TypedFailure) as caught:
                values.to_integer(str(high) + "9", sql_type)
            self.assertEqual(caught.exception.reason, "INTEGER_OVERFLOW")

    def test_target_domain_is_checked_by_the_adapter_not_by_the_cast(self):
        self.assertEqual(values.to_integer("1", sc.SMALLINT), 1)


class CoerceTest(unittest.TestCase):
    def test_empty_is_null_for_every_type(self):
        for sql_type in (sc.BIGINT, sc.INTEGER, sc.SMALLINT, sc.NUMERIC, sc.TEXT):
            self.assertIsNone(values.coerce("", sql_type))

    def test_text_is_returned_verbatim(self):
        for token in ("XNA", "XAP", "X", "Unknown", "not specified", "  padded ", "0", "-1"):
            self.assertEqual(values.coerce(token, sc.TEXT), token)

    def test_failure_carries_role_ordinal_column_and_no_token(self):
        secret = "12345-SECRET"
        with self.assertRaises(values.TypedFailure) as caught:
            values.coerce(secret, sc.NUMERIC, role="application_train", ordinal=17,
                          column="amt_income_total")
        error = caught.exception
        self.assertEqual((error.role, error.ordinal, error.column),
                         ("application_train", 17, "amt_income_total"))
        self.assertEqual(error.reason, "NUMERIC_MALFORMED")
        self.assertNotIn(secret, str(error))

    def test_integer_conversion_uses_the_column_type_range(self):
        with self.assertRaises(values.TypedFailure) as caught:
            values.coerce(str(sc.INTEGER_RANGE[1] + 1), sc.INTEGER, role="bureau",
                          ordinal=3, column="cnt_credit_prolong")
        self.assertEqual(caught.exception.reason, "INTEGER_OVERFLOW")


if __name__ == "__main__":
    unittest.main()
