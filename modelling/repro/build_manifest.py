#!/usr/bin/env python3
"""Freeze the P3 fold manifest from the five historical OOF files.

Only `sk_id_curr`, `target` and `fold` are read. The historical prediction columns are never
opened, so no old model output can influence the rebuild.

The manifest is a fixed input to the rebuild, not a derived artefact: its own generation
provenance is the historical five-fold split, which this script records but does not claim to
have reconstructed.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

import pandas as pd

import dataio


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--oof-dir", required=True, help="historical group7 fairness OOF directory")
    parser.add_argument("--dataset", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)

    manifest, sources = dataio.read_fold_manifest(args.oof_dir)
    target_check = dataio.verify_targets(args.dataset, manifest)
    if not target_check["id_set_matches"] or target_check["target_mismatches"]:
        raise SystemExit("manifest targets disagree with the frozen labelled source: %s"
                         % target_check)

    os.makedirs(args.out, mode=0o700, exist_ok=True)
    manifest_path = os.path.join(args.out, "P3_FOLD_MANIFEST.csv")
    manifest_sha = dataio.write_manifest(manifest, manifest_path)
    os.chmod(manifest_path, 0o600)

    per_fold = {}
    for fold in range(1, 6):
        subset = manifest[manifest["fold"] == fold]
        per_fold[str(fold)] = {"rows": int(len(subset)),
                               "positives": int(subset["target"].sum()),
                               "first_id": int(subset["sk_id_curr"].min()),
                               "last_id": int(subset["sk_id_curr"].max())}

    provenance = {
        "label": "Out-of-fold training partition (246,008)",
        "manifest": "P3_FOLD_MANIFEST.csv",
        "manifest_sha256": manifest_sha,
        "columns": ["sk_id_curr", "target", "fold"],
        "rows": int(len(manifest)),
        "positives": int(manifest["target"].sum()),
        "observed_rate": float(manifest["target"].mean()),
        "folds": per_fold,
        "disjointness": "sk_id_curr is unique across the five files",
        "source_files": sources,
        "source_columns_used": ["sk_id_curr", "target", "fold"],
        "source_columns_not_read": ["p_gradient_boosted", "p_logistic"],
        "target_verification": target_check,
        "generation_note": (
            "Fold membership is taken from the historical 2026-11-09 OOF run and frozen as an "
            "immutable input. This script does not reconstruct the original split and makes no "
            "claim about the code that produced it; see the provenance limitation recorded in "
            "docs/PROVENANCE.md."
        ),
    }
    provenance_path = os.path.join(args.out, "FOLD_MANIFEST_PROVENANCE.json")
    with open(provenance_path, "w", encoding="utf-8") as handle:
        json.dump(provenance, handle, indent=2)
        handle.write("\n")
    os.chmod(provenance_path, 0o600)

    print(json.dumps(provenance, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
