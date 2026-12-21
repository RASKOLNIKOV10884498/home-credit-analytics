#!/usr/bin/env python3
"""PORT-11 — portfolio predicted-risk distribution, concentration and aggregate calibration.

Population: the out-of-fold training partition (246,008). Every output carries that label.

Definitions used here, stated once so they are not confused:

  * **mean predicted probability** — the arithmetic mean of the prediction column;
  * **observed event rate** — positives / rows;
  * **aggregate calibration gap** — mean predicted probability minus observed event rate;
  * **predicted event mass** — the sum of predicted probabilities, compared with the observed
    event count under the QC-10 tolerance.

The aggregate gap is *not* a logistic calibration-in-the-large intercept. That intercept is a
different estimator (a slope-1 logistic regression of the outcome on the logit of the
prediction) and is outside the authorised scope of this work package.

Descriptive only (MD-12): no confidence interval, no significance claim, no causal reading.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys

import numpy as np
import pandas as pd

import dataio
import models

LABEL = "Out-of-fold training partition (246,008)"
QUANTILES = (0.01, 0.05, 0.10, 0.25, 0.50, 0.75, 0.90, 0.95, 0.99)
TOP_SHARES = (0.01, 0.05, 0.10, 0.20)
BIN_WIDTH = 0.01
BIN_COUNT = 100
TOLERANCE_EVENTS = 198
QUANTILE_METHOD = "linear"


def quantile(values: np.ndarray, q: float) -> float:
    """Linear interpolation on the sorted sample, index = q * (n - 1)."""
    ordered = np.sort(values)
    position = q * (len(ordered) - 1)
    lower = int(math.floor(position))
    upper = int(math.ceil(position))
    if lower == upper:
        return float(ordered[lower])
    weight = position - lower
    return float(ordered[lower] * (1.0 - weight) + ordered[upper] * weight)


def histogram(values: np.ndarray):
    """0.01-wide bins over [0,1]; lower-inclusive, upper-exclusive; final bin includes 1.0."""
    index = np.floor(values * BIN_COUNT).astype("int64")
    index = np.clip(index, 0, BIN_COUNT - 1)
    counts = np.bincount(index, minlength=BIN_COUNT)
    rows = []
    for b in range(BIN_COUNT):
        rows.append({
            "bin": b,
            "lower": round(b * BIN_WIDTH, 2),
            "upper": round((b + 1) * BIN_WIDTH, 2),
            "includes_upper": b == BIN_COUNT - 1,
            "count": int(counts[b]),
        })
    return rows


def concentration(frame: pd.DataFrame, column: str):
    total_mass = float(frame[column].sum())
    total_events = int(frame["target"].sum())
    if total_events == 0:
        raise SystemExit("concentration requires at least one observed event")
    if total_mass <= 0:
        raise SystemExit("concentration requires a positive predicted mass")
    rows = []
    ordered = frame.sort_values([column, "sk_id_curr"], ascending=[False, True],
                                kind="mergesort").reset_index(drop=True)
    for share in TOP_SHARES:
        size = int(math.ceil(share * len(frame)))
        top = ordered.iloc[:size]
        cutoff = float(top[column].iloc[-1])
        ties = int((frame[column] == cutoff).sum())
        mass = float(top[column].sum())
        events = int(top["target"].sum())
        rows.append({
            "model": column,
            "top_share": share,
            "group_size": size,
            "cutoff_prediction": cutoff,
            "ties_at_cutoff": ties,
            "predicted_mass": mass,
            "mass_share": mass / total_mass,
            "events": events,
            "event_share": events / total_events,
            "observed_rate": events / size,
            "portfolio_rate": total_events / len(frame),
        })
    return rows


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--oof", required=True, help="OOF_PREDICTIONS.csv")
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)

    frame = pd.read_csv(args.oof)
    if len(frame) != dataio.EXPECTED_ROWS:
        raise SystemExit("PORT-11 requires the 246,008-row P3 OOF population")
    if int(frame["target"].sum()) != dataio.EXPECTED_POSITIVES:
        raise SystemExit("observed event count does not match 19,860")

    observed_rate = float(frame["target"].mean())
    observed_events = int(frame["target"].sum())

    summary_rows, distribution_rows, concentration_rows = [], [], []
    for family in models.FAMILIES:
        column = "p_" + family
        values = frame[column].to_numpy(dtype="float64")
        if not np.isfinite(values).all() or values.min() < 0 or values.max() > 1:
            raise SystemExit("%s is not a valid probability vector" % column)

        total = float(values.sum())
        mean = float(values.mean())
        gap = mean - observed_rate
        difference = total - observed_events
        summary_rows.append({
            "label": LABEL,
            "model": column,
            "n": int(len(values)),
            "observed_events": observed_events,
            "observed_rate": observed_rate,
            "sum_predicted": total,
            "mean_predicted": mean,
            "aggregate_calibration_gap": gap,
            "absolute_event_difference": abs(difference),
            "signed_event_difference": difference,
            "relative_event_difference": difference / observed_events,
            "tolerance_events": TOLERANCE_EVENTS,
            "tolerance_status": "PASS" if abs(difference) <= TOLERANCE_EVENTS else "FAIL",
        })

        for q in QUANTILES:
            distribution_rows.append({
                "label": LABEL,
                "model": column,
                "kind": "quantile",
                "name": "p%02d" % int(round(q * 100)),
                "value": quantile(values, q),
                "count": None,
            })
        for row in histogram(values):
            distribution_rows.append({
                "label": LABEL,
                "model": column,
                "kind": "histogram",
                "name": "[%.2f,%.2f%s" % (row["lower"], row["upper"],
                                          "]" if row["includes_upper"] else ")"),
                "value": None,
                "count": row["count"],
            })

        concentration_rows.extend(concentration(frame, column))

    os.makedirs(args.out, mode=0o700, exist_ok=True)
    summary_path = os.path.join(args.out, "port11_summary.csv")
    pd.DataFrame(summary_rows).to_csv(summary_path, index=False, lineterminator="\n",
                                     float_format="%.12g")
    distribution_path = os.path.join(args.out, "port11_distribution.csv")
    pd.DataFrame(distribution_rows).to_csv(distribution_path, index=False, lineterminator="\n",
                                           float_format="%.12g")
    concentration_path = os.path.join(args.out, "port11_concentration.csv")
    pd.DataFrame(concentration_rows).to_csv(concentration_path, index=False,
                                            lineterminator="\n", float_format="%.12g")

    histogram_totals = {}
    for family in models.FAMILIES:
        column = "p_" + family
        counts = [r["count"] for r in distribution_rows
                  if r["model"] == column and r["kind"] == "histogram"]
        histogram_totals[column] = int(sum(counts))

    validation = {
        "label": LABEL,
        "population": {"n": int(len(frame)), "observed_events": observed_events,
                       "observed_rate": observed_rate},
        "configuration": {
            "quantile_method": QUANTILE_METHOD,
            "quantiles": list(QUANTILES),
            "histogram_bins": BIN_COUNT,
            "histogram_width": BIN_WIDTH,
            "histogram_boundary_rule": "lower-inclusive, upper-exclusive; final bin includes 1.0",
            "top_shares": list(TOP_SHARES),
            "group_size_rule": "ceil(share * 246008)",
            "ranking_rule": "descending prediction, ascending sk_id_curr for ties",
            "tolerance_events": TOLERANCE_EVENTS,
            "tolerance_rule": "|sum(p) - 19860| <= 198",
        },
        "checks": {
            "row_count": {"status": "PASS", "detail": int(len(frame))},
            "observed_events": {"status": "PASS", "detail": observed_events},
            "histogram_counts_sum_to_n": {
                "status": "PASS" if all(v == len(frame) for v in histogram_totals.values())
                else "FAIL",
                "detail": histogram_totals,
            },
            "probability_bounds": {
                "status": "PASS",
                "detail": {f: {"min": float(frame[f].min()), "max": float(frame[f].max())}
                           for f in ("p_" + x for x in models.FAMILIES)},
            },
        },
        "tolerance": {row["model"]: {"status": row["tolerance_status"],
                                     "absolute_event_difference":
                                         row["absolute_event_difference"],
                                     "mean_probability_equivalent":
                                         row["absolute_event_difference"] / len(frame)}
                      for row in summary_rows},
        "inputs": {"OOF_PREDICTIONS.csv": dataio.sha256_file(args.oof)},
        "outputs": {},
    }
    for path in (summary_path, distribution_path, concentration_path):
        validation["outputs"][os.path.basename(path)] = dataio.sha256_file(path)

    validation_path = os.path.join(args.out, "port11_validation.json")
    with open(validation_path, "w", encoding="utf-8") as handle:
        json.dump(validation, handle, indent=2)
        handle.write("\n")
    os.chmod(validation_path, 0o600)

    print(json.dumps(summary_rows, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
