#!/usr/bin/env python3
"""Assemble and validate the rebuilt out-of-fold predictions.

Every check either passes or aborts the assembly. Nothing is repaired, dropped or imputed:
a failed contract means the run is not a valid OOF dataset.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

import numpy as np
import pandas as pd

import dataio
import models

EXPECTED_COLUMNS = ["sk_id_curr", "target", "fold", "p_gradient_boosted", "p_logistic"]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--folds", required=True, help="directory holding oof_fold*.csv")
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)

    manifest = pd.read_csv(args.manifest)
    dataio.validate_manifest(manifest, check_sources=False)

    frames = []
    sources = {}
    for fold in range(1, dataio.FOLD_COUNT + 1):
        path = os.path.join(args.folds, "oof_fold%d.csv" % fold)
        frame = pd.read_csv(path)
        if list(frame.columns) != EXPECTED_COLUMNS:
            raise SystemExit("%s columns %s != %s" % (path, list(frame.columns), EXPECTED_COLUMNS))
        if set(frame["fold"].unique()) != {fold}:
            raise SystemExit("%s contains a foreign fold value" % path)
        if len(frame) != dataio.EXPECTED_FOLD_ROWS[fold]:
            raise SystemExit("%s rows %d != %d" % (path, len(frame),
                                                   dataio.EXPECTED_FOLD_ROWS[fold]))
        sources[os.path.basename(path)] = dataio.sha256_file(path)
        frames.append(frame)

    oof = pd.concat(frames, ignore_index=True).sort_values("sk_id_curr").reset_index(drop=True)

    checks = {}

    def check(name, passed, detail):
        checks[name] = {"status": "PASS" if passed else "FAIL", "detail": detail}
        if not passed:
            raise SystemExit("OOF validation failed at %s: %s" % (name, detail))

    check("row_count", len(oof) == dataio.EXPECTED_ROWS,
          {"observed": int(len(oof)), "expected": dataio.EXPECTED_ROWS})
    check("unique_ids", bool(oof["sk_id_curr"].is_unique),
          {"unique": int(oof["sk_id_curr"].nunique())})
    check("target_binary", set(oof["target"].unique()) <= {0, 1},
          {"values": sorted(int(x) for x in oof["target"].unique())})
    check("positive_count", int(oof["target"].sum()) == dataio.EXPECTED_POSITIVES,
          {"observed": int(oof["target"].sum()), "expected": dataio.EXPECTED_POSITIVES})
    fold_counts = {int(k): int(v) for k, v in oof.groupby("fold").size().items()}
    check("fold_counts", fold_counts == dataio.EXPECTED_FOLD_ROWS,
          {"observed": fold_counts, "expected": dataio.EXPECTED_FOLD_ROWS})
    check("fold_domain", set(fold_counts) == {1, 2, 3, 4, 5}, {"folds": sorted(fold_counts)})

    manifest_ids = set(int(x) for x in manifest["sk_id_curr"])
    check("id_set_equals_manifest", set(int(x) for x in oof["sk_id_curr"]) == manifest_ids,
          {"oof_ids": int(len(manifest_ids))})

    merged = oof.merge(manifest[["sk_id_curr", "target", "fold"]], on="sk_id_curr",
                       how="left", suffixes=("", "_manifest"), validate="one_to_one")
    check("target_matches_manifest",
          bool((merged["target"] == merged["target_manifest"]).all()),
          {"mismatches": int((merged["target"] != merged["target_manifest"]).sum())})
    check("fold_matches_manifest",
          bool((merged["fold"] == merged["fold_manifest"]).all()),
          {"mismatches": int((merged["fold"] != merged["fold_manifest"]).sum())})

    for family in models.FAMILIES:
        column = "p_" + family
        values = oof[column]
        check("%s_no_nulls" % column, bool(values.notna().all()),
              {"nulls": int(values.isna().sum())})
        check("%s_numeric" % column, bool(pd.api.types.is_numeric_dtype(values)),
              {"dtype": str(values.dtype)})
        check("%s_in_unit_interval" % column,
              bool(values.min() >= 0.0 and values.max() <= 1.0),
              {"min": float(values.min()), "max": float(values.max())})

    per_fold = {}
    for fold in range(1, 6):
        subset = oof[oof["fold"] == fold]
        entry = {"rows": int(len(subset)), "positives": int(subset["target"].sum()),
                 "observed_rate": round(float(subset["target"].mean()), 8)}
        for family in models.FAMILIES:
            column = "p_" + family
            entry[column] = {"mean": round(float(subset[column].mean()), 8),
                             "sum": round(float(subset[column].sum()), 4)}
        per_fold[str(fold)] = entry

    summary = {}
    observed_rate = float(oof["target"].mean())
    for family in models.FAMILIES:
        column = "p_" + family
        summary[column] = {
            "n": int(len(oof)),
            "sum": float(oof[column].sum()),
            "mean": float(oof[column].mean()),
            "observed_rate": observed_rate,
            "absolute_event_difference": float(oof[column].sum() - oof["target"].sum()),
        }

    validation = {
        "label": "Out-of-fold training partition (246,008)",
        "checks": checks,
        "overall_status": "PASS",
        "per_fold": per_fold,
        "summary": summary,
        "sources": sources,
        "columns": EXPECTED_COLUMNS,
    }

    os.makedirs(args.out, mode=0o700, exist_ok=True)
    predictions_path = os.path.join(args.out, "OOF_PREDICTIONS.csv")
    oof.to_csv(predictions_path, index=False, lineterminator="\n", float_format="%.17g")
    os.chmod(predictions_path, 0o600)
    validation["outputs"] = {os.path.basename(predictions_path):
                             dataio.sha256_file(predictions_path)}

    validation_path = os.path.join(args.out, "OOF_VALIDATION.json")
    with open(validation_path, "w", encoding="utf-8") as handle:
        json.dump(validation, handle, indent=2)
        handle.write("\n")
    os.chmod(validation_path, 0o600)

    print(json.dumps({"overall_status": "PASS", "rows": int(len(oof)),
                      "positives": int(oof["target"].sum()),
                      "summary": summary}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
