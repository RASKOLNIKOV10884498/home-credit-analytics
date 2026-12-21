#!/usr/bin/env python3
"""One outer fold of the reproducible five-fold OOF rebuild.

For outer fold k:

  * training population = the four other folds (196,806 or 196,807 rows);
  * held-out population = fold k (49,202 or 49,201 rows);
  * preprocessing is fitted on the outer training population only, including the
    numeric / one-hot / target-encoded column grouping;
  * each model is wrapped in `CalibratedClassifierCV(method="isotonic", cv=StratifiedKFold(3))`,
    which refits the whole pipeline on three internal training folds and fits an isotonic
    calibrator on each internal validation fold (`ensemble=True`, the scikit-learn default);
  * predictions are produced only for the held-out fold.

The held-out fold's outcomes are never passed to `fit`. This is enforced structurally (the
estimator only ever sees `X_tr`, `y_tr`) and asserted after the fact by the fold provenance
record.

Run one fold per process: the memory envelope is sized for a single fold.
"""

from __future__ import annotations

import argparse
import gc
import json
import os
import platform
import sys
import time

import numpy as np
import pandas as pd
import sklearn
from sklearn.calibration import CalibratedClassifierCV
from sklearn.model_selection import StratifiedKFold

import dataio
import models
import preprocess as pp

CALIBRATION_FOLDS = 3
CALIBRATION_METHOD = "isotonic"


def calibrated_model(family: str, features, train_frame):
    """The approved pipeline wrapped in the approved isotonic calibration procedure."""
    base = models.build_pipeline(family, models.make_estimator(family), features, train_frame)
    return CalibratedClassifierCV(
        estimator=base,
        method=CALIBRATION_METHOD,
        cv=StratifiedKFold(n_splits=CALIBRATION_FOLDS, shuffle=True, random_state=pp.SEED),
    )


def calibration_structure(model: CalibratedClassifierCV):
    """Describe what the calibrator actually did, without assuming internals."""
    detail = {"method": CALIBRATION_METHOD, "ensemble": bool(model.ensemble),
              "internal_folds": CALIBRATION_FOLDS, "sub_models": None, "calibrators": []}
    subs = getattr(model, "calibrated_classifiers_", None)
    if subs is None:
        return detail
    detail["sub_models"] = len(subs)
    for sub in subs:
        entry = {}
        estimator = getattr(sub, "estimator", None)
        if estimator is not None and hasattr(estimator, "named_steps"):
            entry["pipeline_fingerprint"] = pp.fitted_fingerprint(estimator)
            inner = estimator.named_steps.get("model")
            if inner is not None and hasattr(inner, "n_iter_"):
                entry["n_iter"] = int(np.asarray(inner.n_iter_).ravel()[0])
        calibrators = getattr(sub, "calibrators", None)
        if calibrators:
            first = calibrators[0]
            entry["calibrator_class"] = type(first).__name__
            entry["calibrator_params"] = {k: v for k, v in first.get_params().items()
                                          if k in ("y_min", "y_max", "out_of_bounds")}
        detail["calibrators"].append(entry)
    return detail


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dataset", required=True)
    parser.add_argument("--manifest", required=True, help="frozen P3 fold manifest CSV")
    parser.add_argument("--out", required=True)
    parser.add_argument("--fold", type=int, required=True, choices=range(1, 6))
    args = parser.parse_args(argv)

    started = time.time()
    features = [line.strip() for line in
                open(os.path.join(args.dataset, "features.txt")) if line.strip()]
    manifest = pd.read_csv(args.manifest)
    dataio.validate_manifest(manifest, check_sources=False)

    frame = dataio.load_p3_frame(args.dataset, manifest, features)
    train_frame = frame[frame["fold"] != args.fold].reset_index(drop=True)
    valid_frame = frame[frame["fold"] == args.fold].reset_index(drop=True)

    if len(train_frame) + len(valid_frame) != dataio.EXPECTED_ROWS:
        raise SystemExit("fold partition does not cover the P3 population")
    if set(train_frame["sk_id_curr"]) & set(valid_frame["sk_id_curr"]):
        raise SystemExit("held-out fold overlaps the training population")

    X_tr, y_tr = train_frame[features], train_frame["target"].to_numpy()
    X_va = valid_frame[features]

    output = pd.DataFrame({
        "sk_id_curr": valid_frame["sk_id_curr"].to_numpy(),
        "target": valid_frame["target"].to_numpy(),
        "fold": args.fold,
    })

    diagnostics = {
        "fold": args.fold,
        "seed": pp.SEED,
        "rows": {"train": int(len(train_frame)), "held_out": int(len(valid_frame)),
                 "p3_total": int(len(frame))},
        "positives": {"train": int(y_tr.sum()), "held_out": int(valid_frame["target"].sum())},
        "train_folds": sorted(int(x) for x in train_frame["fold"].unique()),
        "held_out_positive_rate": round(float(valid_frame["target"].mean()), 6),
        "train_positive_rate": round(float(y_tr.mean()), 6),
        "features": len(features),
        "models": {},
    }

    for family in models.FAMILIES:
        family_started = time.time()
        model = calibrated_model(family, features, train_frame)
        model.fit(X_tr, y_tr)
        probability = model.predict_proba(X_va)[:, 1]

        if len(probability) != len(valid_frame):
            raise SystemExit("prediction length does not match the held-out fold")
        if not np.isfinite(probability).all():
            raise SystemExit("non-finite predictions for %s" % family)
        if probability.min() < 0.0 or probability.max() > 1.0:
            raise SystemExit("predictions outside [0,1] for %s" % family)

        output["p_" + family] = probability
        diagnostics["models"][family] = {
            "config_name": models.MODEL_CONFIGURATIONS[family]["config_name"],
            "estimator": models.MODEL_CONFIGURATIONS[family]["estimator"],
            "params": models.MODEL_CONFIGURATIONS[family]["params"],
            "calibration": calibration_structure(model),
            "prediction_summary": {
                "mean": round(float(probability.mean()), 8),
                "min": round(float(probability.min()), 8),
                "max": round(float(probability.max()), 8),
            },
            "elapsed_seconds": round(time.time() - family_started, 1),
        }
        print("fold %d %-16s mean=%.6f sum=%.1f (%.1fs)"
              % (args.fold, family, probability.mean(), probability.sum(),
                 time.time() - family_started), flush=True)

        del model, probability
        gc.collect()

    os.makedirs(args.out, mode=0o700, exist_ok=True)
    predictions_path = os.path.join(args.out, "oof_fold%d.csv" % args.fold)
    output.to_csv(predictions_path, index=False, lineterminator="\n")
    os.chmod(predictions_path, 0o600)

    diagnostics["environment"] = {
        "python": platform.python_version(),
        "numpy": np.__version__,
        "pandas": pd.__version__,
        "scikit_learn": sklearn.__version__,
        "platform": platform.platform(),
    }
    diagnostics["elapsed_seconds"] = round(time.time() - started, 1)
    diagnostics["outputs"] = {
        "oof_fold%d.csv" % args.fold: dataio.sha256_file(predictions_path)}
    provenance_path = os.path.join(args.out, "fold%d_provenance.json" % args.fold)
    with open(provenance_path, "w", encoding="utf-8") as handle:
        json.dump(diagnostics, handle, indent=2)
        handle.write("\n")
    os.chmod(provenance_path, 0o600)

    print("wrote %s (%d rows)" % (predictions_path, len(output)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
