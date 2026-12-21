#!/usr/bin/env python3
"""Independent recomputation of PORT-11 using only the Python standard library.

Why this counts as independent: it shares no code, no parser and no arithmetic routine with
`port11.py`. It reads the CSV with `csv.reader` instead of pandas, sums with `math.fsum`
(exact, correctly rounded) instead of NumPy's pairwise summation, sorts with Timsort instead
of pandas' mergesort, and implements the quantile, histogram and concentration rules directly.
The two paths share the *definitions* — that is unavoidable, since both must compute the same
quantity — but not the implementation.

It then compares its own numbers with the primary outputs and records every delta. A
disagreement beyond the documented tolerance is a validation failure.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import sys

RELATIVE_TOLERANCE = 1e-9
ABSOLUTE_TOLERANCE = 1e-12
QUANTILES = (0.01, 0.05, 0.10, 0.25, 0.50, 0.75, 0.90, 0.95, 0.99)
TOP_SHARES = (0.01, 0.05, 0.10, 0.20)
BIN_COUNT = 100
TOLERANCE_EVENTS = 198


def close(left: float, right: float) -> bool:
    return math.isclose(left, right, rel_tol=RELATIVE_TOLERANCE, abs_tol=ABSOLUTE_TOLERANCE)


def linear_quantile(ordered, q: float) -> float:
    position = q * (len(ordered) - 1)
    lower = int(math.floor(position))
    upper = int(math.ceil(position))
    if lower == upper:
        return ordered[lower]
    weight = position - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def load(path: str):
    ids, targets, predictions = [], [], {"p_gradient_boosted": [], "p_logistic": []}
    with open(path, newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            ids.append(int(row["sk_id_curr"]))
            targets.append(int(row["target"]))
            for column in predictions:
                predictions[column].append(float(row[column]))
    return ids, targets, predictions


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--oof", required=True)
    parser.add_argument("--primary", required=True, help="directory with the primary CSVs")
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)

    ids, targets, predictions = load(args.oof)
    n = len(ids)
    events = sum(targets)
    rate = events / n

    checks = []
    discrepancies = []

    def record(name, ok, detail):
        checks.append({"check": name, "status": "PASS" if ok else "FAIL", "detail": detail})
        if not ok:
            discrepancies.append({"check": name, "detail": detail})

    record("row_count", n == 246008, {"independent": n, "expected": 246008})
    record("event_count", events == 19860, {"independent": events, "expected": 19860})

    primary_summary = {r["model"]: r for r in
                       csv.DictReader(open(os.path.join(args.primary, "port11_summary.csv")))}
    primary_distribution = list(csv.DictReader(
        open(os.path.join(args.primary, "port11_distribution.csv"))))
    primary_concentration = list(csv.DictReader(
        open(os.path.join(args.primary, "port11_concentration.csv"))))

    independent_summary = {}
    for column, values in predictions.items():
        total = math.fsum(values)
        mean = total / n
        difference = total - events
        independent_summary[column] = {
            "n": n, "observed_events": events, "observed_rate": rate,
            "sum_predicted": total, "mean_predicted": mean,
            "aggregate_calibration_gap": mean - rate,
            "absolute_event_difference": abs(difference),
            "relative_event_difference": difference / events,
            "tolerance_status": "PASS" if abs(difference) <= TOLERANCE_EVENTS else "FAIL",
        }

        row = primary_summary[column]
        for field in ("n", "observed_events"):
            ok = int(row[field]) == independent_summary[column][field]
            record("%s.%s" % (column, field), ok,
                   {"primary": int(row[field]), "independent": independent_summary[column][field]})
        for field in ("observed_rate", "sum_predicted", "mean_predicted",
                      "aggregate_calibration_gap", "absolute_event_difference",
                      "relative_event_difference"):
            ok = close(float(row[field]), independent_summary[column][field])
            record("%s.%s" % (column, field), ok,
                   {"primary": float(row[field]),
                    "independent": independent_summary[column][field],
                    "delta": float(row[field]) - independent_summary[column][field]})
        record("%s.tolerance_status" % column,
               row["tolerance_status"] == independent_summary[column]["tolerance_status"],
               {"primary": row["tolerance_status"],
                "independent": independent_summary[column]["tolerance_status"]})

        ordered = sorted(values)
        for q in QUANTILES:
            name = "p%02d" % int(round(q * 100))
            primary_value = next(float(r["value"]) for r in primary_distribution
                                 if r["model"] == column and r["kind"] == "quantile"
                                 and r["name"] == name)
            independent_value = linear_quantile(ordered, q)
            record("%s.quantile.%s" % (column, name), close(primary_value, independent_value),
                   {"primary": primary_value, "independent": independent_value,
                    "delta": primary_value - independent_value})

        counts = [0] * BIN_COUNT
        for value in values:
            index = int(math.floor(value * BIN_COUNT))
            counts[min(max(index, 0), BIN_COUNT - 1)] += 1
        primary_counts = [int(r["count"]) for r in primary_distribution
                          if r["model"] == column and r["kind"] == "histogram"]
        record("%s.histogram_counts" % column, counts == primary_counts,
               {"mismatched_bins": sum(1 for a, b in zip(counts, primary_counts) if a != b),
                "independent_total": sum(counts), "primary_total": sum(primary_counts)})

        ranked = sorted(zip(values, ids, targets), key=lambda x: (-x[0], x[1]))
        total_mass = total
        for share in TOP_SHARES:
            size = int(math.ceil(share * n))
            group = ranked[:size]
            cutoff = group[-1][0]
            ties = sum(1 for value in values if value == cutoff)
            mass = math.fsum(item[0] for item in group)
            group_events = sum(item[2] for item in group)
            primary_row = next(r for r in primary_concentration
                               if r["model"] == column and float(r["top_share"]) == share)
            comparisons = {
                "group_size": (int(primary_row["group_size"]), size),
                "ties_at_cutoff": (int(primary_row["ties_at_cutoff"]), ties),
                "events": (int(primary_row["events"]), group_events),
            }
            for field, (primary_value, independent_value) in comparisons.items():
                record("%s.concentration.%s.%s" % (column, share, field),
                       primary_value == independent_value,
                       {"primary": primary_value, "independent": independent_value})
            for field, independent_value in (("cutoff_prediction", cutoff),
                                             ("predicted_mass", mass),
                                             ("mass_share", mass / total_mass),
                                             ("event_share", group_events / events),
                                             ("observed_rate", group_events / size)):
                primary_value = float(primary_row[field])
                record("%s.concentration.%s.%s" % (column, share, field),
                       close(primary_value, independent_value),
                       {"primary": primary_value, "independent": independent_value,
                        "delta": primary_value - independent_value})

    failures = [c for c in checks if c["status"] == "FAIL"]
    payload = {
        "label": "Out-of-fold training partition (246,008)",
        "method": "standard-library recomputation (csv, math.fsum, Timsort)",
        "independence_statement": (
            "Shares no code, parser, summation routine or sort implementation with port11.py; "
            "shares only the mathematical definitions."
        ),
        "tolerance": {"relative": RELATIVE_TOLERANCE, "absolute": ABSOLUTE_TOLERANCE},
        "checks_total": len(checks),
        "checks_passed": len(checks) - len(failures),
        "checks_failed": len(failures),
        "overall_status": "PASS" if not failures else "FAIL",
        "discrepancies": discrepancies,
        "checks": checks,
        "independent_summary": independent_summary,
    }

    os.makedirs(args.out, mode=0o700, exist_ok=True)
    path = os.path.join(args.out, "PORT11_INDEPENDENT_VALIDATION.json")
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2)
        handle.write("\n")
    os.chmod(path, 0o600)

    print(json.dumps({"overall_status": payload["overall_status"],
                      "checks": len(checks), "failed": len(failures),
                      "independent_summary": independent_summary}, indent=2))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
