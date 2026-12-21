#!/usr/bin/env python3
"""Contract tests for the reproducible OOF rebuild.

These test the definitions that the rebuild depends on, not the model accuracy: sentinel
handling, column grouping, train-only fitting, the quantile convention, histogram boundary
rules, deterministic tie handling and the QC-10 tolerance rule.

Run inside the pinned image:

    python -m unittest -v test_contract
"""

from __future__ import annotations

import math
import unittest

import numpy as np
import pandas as pd

import port11
import preprocess as pp


class SentinelTests(unittest.TestCase):
    def frame(self):
        return pd.DataFrame({
            "days_employed": [365243.0, 100.0, -50.0],
            "amt_annuity": [1000.0, 0.0, -5.0],
            "amt_income_total": [50000.0, 60000.0, 0.0],
        })

    def test_sentinel_becomes_missing_with_indicator(self):
        out = pp.SentinelConverter().fit_transform(self.frame())
        self.assertTrue(math.isnan(out.loc[0, "days_employed"]))
        self.assertEqual(int(out.loc[0, "days_employed_is_sentinel"]), 1)
        self.assertEqual(int(out.loc[1, "days_employed_is_sentinel"]), 0)
        self.assertEqual(float(out.loc[1, "days_employed"]), 100.0)

    def test_non_positive_amounts_become_missing(self):
        out = pp.SentinelConverter().fit_transform(self.frame())
        self.assertTrue(math.isnan(out.loc[1, "amt_annuity"]))
        self.assertTrue(math.isnan(out.loc[2, "amt_annuity"]))
        self.assertTrue(math.isnan(out.loc[2, "amt_income_total"]))
        self.assertEqual(float(out.loc[0, "amt_annuity"]), 1000.0)

    def test_transform_is_idempotent(self):
        converter = pp.SentinelConverter().fit(self.frame())
        once = converter.transform(self.frame())
        twice = converter.transform(once)
        pd.testing.assert_frame_equal(once, twice)


class ColumnGroupTests(unittest.TestCase):
    def test_cardinality_threshold(self):
        frame = pd.DataFrame({
            "num": [float(i) for i in range(25)],
            "low": ["a" if i % 2 else "b" for i in range(25)],
            "high": [str(i) for i in range(25)],
        })
        numeric, low, high = pp.column_groups(["num", "low", "high"], frame)
        self.assertEqual(numeric, ["num"])
        self.assertEqual(low, ["low"])
        self.assertEqual(high, ["high"])


class TrainOnlyFittingTests(unittest.TestCase):
    def test_numeric_statistics_come_from_the_training_frame(self):
        train = pd.DataFrame({"x": [1.0, 2.0, 3.0, np.nan], "cat": ["a", "a", "b", "b"]})
        held_out = pd.DataFrame({"x": [1000.0], "cat": ["unseen"]})
        pipeline = pp.build_pipeline(["x", "cat"], train, scale_numeric=True)
        pipeline.fit(train[["x", "cat"]], [0, 0, 1, 1])

        statistics = pipeline.named_steps["preprocess"].transformers_[0][1] \
            .named_steps["impute"].statistics_
        self.assertAlmostEqual(float(statistics[0]), 2.0)

        transformed = pipeline.transform(held_out[["x", "cat"]])
        self.assertEqual(transformed.shape[0], 1)


class QuantileTests(unittest.TestCase):
    def test_linear_interpolation(self):
        values = np.array([1.0, 2.0, 3.0, 4.0])
        self.assertEqual(port11.quantile(values, 0.0), 1.0)
        self.assertEqual(port11.quantile(values, 1.0), 4.0)
        self.assertAlmostEqual(port11.quantile(values, 0.5), 2.5)
        self.assertAlmostEqual(port11.quantile(values, 0.25), 1.75)

    def test_single_value(self):
        self.assertEqual(port11.quantile(np.array([0.4]), 0.9), 0.4)


class HistogramTests(unittest.TestCase):
    def test_boundaries_and_totals(self):
        values = np.array([0.0, 0.5, 0.999, 1.0])
        rows = port11.histogram(values)
        self.assertEqual(len(rows), 100)
        self.assertEqual(rows[0]["count"], 1)
        self.assertEqual(rows[50]["count"], 1)
        self.assertEqual(rows[99]["count"], 2)
        self.assertTrue(rows[99]["includes_upper"])
        self.assertEqual(sum(r["count"] for r in rows), len(values))

    def test_empty_bins_are_retained(self):
        rows = port11.histogram(np.array([0.005]))
        self.assertEqual(sum(r["count"] for r in rows), 1)
        self.assertEqual(rows[99]["count"], 0)


class ConcentrationTests(unittest.TestCase):
    def test_group_size_and_tie_order(self):
        frame = pd.DataFrame({
            "sk_id_curr": [1, 2, 3, 4, 5, 6, 7, 8],
            "target": [1, 0, 1, 0, 1, 0, 1, 0],
            "p_model": [0.9, 0.9, 0.8, 0.7, 0.6, 0.5, 0.4, 0.3],
        })
        rows = port11.concentration(frame, "p_model")
        top = next(r for r in rows if r["top_share"] == 0.01)
        self.assertEqual(top["group_size"], 1)
        self.assertEqual(top["ties_at_cutoff"], 2)
        self.assertAlmostEqual(top["cutoff_prediction"], 0.9)
        self.assertEqual(top["events"], 1)

    def test_group_size_is_ceiling(self):
        frame = pd.DataFrame({
            "sk_id_curr": list(range(1, 101)),
            "target": [1 if i % 10 == 0 else 0 for i in range(100)],
            "p_model": [i / 100 for i in range(100)],
        })
        rows = port11.concentration(frame, "p_model")
        self.assertEqual(next(r for r in rows if r["top_share"] == 0.05)["group_size"], 5)
        self.assertEqual(next(r for r in rows if r["top_share"] == 0.01)["group_size"], 1)


class ToleranceTests(unittest.TestCase):
    def test_rule_boundary(self):
        self.assertTrue(abs(19860 + 198 - 19860) <= port11.TOLERANCE_EVENTS)
        self.assertFalse(abs(19860 + 199 - 19860) <= port11.TOLERANCE_EVENTS)

    def test_mean_probability_equivalent(self):
        self.assertAlmostEqual(198 / 246008, 0.00080485, places=8)


if __name__ == "__main__":
    unittest.main()
