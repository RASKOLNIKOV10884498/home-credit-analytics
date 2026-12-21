#!/usr/bin/env python3
"""Input contracts for the reproducible OOF rebuild.

Two inputs only:

  1. the frozen P3 fold manifest, derived from the five historical OOF files but restricted to
     `sk_id_curr`, `target` and `fold` — the old prediction columns are never read;
  2. the frozen admitted labelled dataset, read through a P3 **ID allowlist** so that sealed
     holdout (P4) feature rows and targets never enter the modelling pipeline.

The allowlist is enforced twice: the Arrow scanner filters on `sk_id_curr` before any feature
or target column is materialised, and the loaded frame is then asserted to contain exactly the
manifest ID set. A mismatch is a hard failure, never a silent drop.
"""

from __future__ import annotations

import csv
import hashlib
import json
import os

import pandas as pd
import pyarrow.dataset as ds

import preprocess as pp

FOLD_COUNT = 5
EXPECTED_ROWS = 246008
EXPECTED_POSITIVES = 19860
EXPECTED_FOLD_ROWS = {1: 49202, 2: 49202, 3: 49202, 4: 49201, 5: 49201}
MANIFEST_COLUMNS = ("sk_id_curr", "target", "fold")


def sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def read_fold_manifest(oof_dir: str):
    """Read only ID, target and fold from the five historical OOF files."""
    frames = []
    sources = {}
    for fold in range(1, FOLD_COUNT + 1):
        path = os.path.join(oof_dir, "oof_fold%d.csv" % fold)
        if not os.path.exists(path):
            raise SystemExit("missing historical fold file: %s" % path)
        sources[os.path.basename(path)] = sha256_file(path)
        rows = []
        with open(path, newline="") as handle:
            reader = csv.DictReader(handle)
            missing = [c for c in MANIFEST_COLUMNS if c not in (reader.fieldnames or [])]
            if missing:
                raise SystemExit("%s lacks columns %s" % (path, missing))
            for record in reader:
                rows.append((int(record["sk_id_curr"]), int(float(record["target"])),
                             int(float(record["fold"]))))
        frame = pd.DataFrame(rows, columns=list(MANIFEST_COLUMNS))
        frame["manifest_source"] = os.path.basename(path)
        frames.append(frame)

    manifest = pd.concat(frames, ignore_index=True)
    validate_manifest(manifest)
    return manifest, sources


def validate_manifest(manifest: pd.DataFrame, check_sources: bool = True) -> None:
    problems = []
    if len(manifest) != EXPECTED_ROWS:
        problems.append("rows %d != %d" % (len(manifest), EXPECTED_ROWS))
    if manifest["sk_id_curr"].duplicated().any():
        problems.append("duplicate sk_id_curr")
    if not set(manifest["target"].unique()) <= {0, 1}:
        problems.append("target not binary")
    if int(manifest["target"].sum()) != EXPECTED_POSITIVES:
        problems.append("positives %d != %d"
                        % (int(manifest["target"].sum()), EXPECTED_POSITIVES))
    counts = manifest.groupby("fold").size().to_dict()
    if counts != EXPECTED_FOLD_ROWS:
        problems.append("fold counts %s != %s" % (counts, EXPECTED_FOLD_ROWS))
    if check_sources and "manifest_source" in manifest.columns:
        for fold, source in zip(manifest["fold"], manifest["manifest_source"]):
            if int(fold) != int(str(source).replace("oof_fold", "").replace(".csv", "")):
                problems.append("fold column disagrees with file name: %s" % source)
                break
    if problems:
        raise SystemExit("fold manifest validation failed: " + "; ".join(problems))


def write_manifest(manifest: pd.DataFrame, path: str) -> str:
    ordered = manifest.sort_values("sk_id_curr").reset_index(drop=True)
    ordered[list(MANIFEST_COLUMNS)].to_csv(path, index=False, lineterminator="\n")
    return sha256_file(path)


def load_p3_frame(dataset_dir: str, manifest: pd.DataFrame, features):
    """Load only the P3 rows, filtered on the ID allowlist before features are materialised."""
    if set(features) & set(pp.EVALUATION_ONLY):
        raise SystemExit("evaluation-only attribute present in the feature list")

    allowed = set(int(x) for x in manifest["sk_id_curr"])
    parquet = os.path.join(dataset_dir, "labelled.parquet")
    dataset = ds.dataset(parquet, format="parquet")

    columns = ["sk_id_curr", "target"] + list(features)
    table = dataset.to_table(columns=columns,
                             filter=ds.field("sk_id_curr").isin(sorted(allowed)))
    frame = table.to_pandas()
    del table

    if len(frame) != len(allowed):
        raise SystemExit("allowlist read returned %d rows, expected %d"
                         % (len(frame), len(allowed)))
    loaded = set(int(x) for x in frame["sk_id_curr"])
    if loaded != allowed:
        raise SystemExit("allowlist read does not reproduce the manifest ID set")

    expected = manifest.set_index("sk_id_curr")["target"]
    actual = frame.set_index("sk_id_curr")["target"]
    if not actual.index.is_unique:
        raise SystemExit("duplicate sk_id_curr in the labelled source")
    mismatch = int((actual.reindex(expected.index) != expected).sum())
    if mismatch:
        raise SystemExit("%d P3 targets disagree with the frozen labelled source" % mismatch)

    frame = frame.merge(manifest[["sk_id_curr", "fold"]], on="sk_id_curr", how="inner",
                        validate="one_to_one")
    if len(frame) != len(allowed):
        raise SystemExit("fold assignment join changed the row count")

    return frame.sort_values("sk_id_curr").reset_index(drop=True)


def verify_targets(dataset_dir: str, manifest: pd.DataFrame) -> dict:
    """Confirm the manifest targets against the frozen labelled source, P3 rows only."""
    allowed = set(int(x) for x in manifest["sk_id_curr"])
    dataset = ds.dataset(os.path.join(dataset_dir, "labelled.parquet"), format="parquet")
    table = dataset.to_table(columns=["sk_id_curr", "target"],
                             filter=ds.field("sk_id_curr").isin(sorted(allowed)))
    frame = table.to_pandas()
    expected = manifest.set_index("sk_id_curr")["target"]
    actual = frame.set_index("sk_id_curr")["target"]
    mismatches = int((actual.reindex(expected.index) != expected).sum())
    return {
        "rows_returned": int(len(frame)),
        "expected_rows": int(len(allowed)),
        "id_set_matches": bool(set(int(x) for x in frame["sk_id_curr"]) == allowed),
        "target_mismatches": mismatches,
    }


def dataset_identity(dataset_dir: str) -> dict:
    meta_path = os.path.join(dataset_dir, "dataset.json")
    features_path = os.path.join(dataset_dir, "features.txt")
    meta = json.load(open(meta_path))
    return {
        "dataset_dir": os.path.abspath(dataset_dir),
        "dataset_json_sha256": sha256_file(meta_path),
        "features_txt_sha256": sha256_file(features_path),
        "labelled_parquet_sha256": sha256_file(os.path.join(dataset_dir, "labelled.parquet")),
        "feature_count": int(meta["features"]["count"]),
        "feature_list_sha256": meta["features"]["list_sha256"],
        "dataset_fingerprint": meta["fingerprints"]["logical_all"],
        "source_manifest_sha256": meta["source"]["source_manifest_sha256"],
        "analysis_definition_version": meta["source"]["analysis_definition_version"],
        "load_run_id": meta["source"]["load_run_id"],
        "populations": meta["populations"],
    }
