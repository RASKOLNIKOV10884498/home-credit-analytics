#!/usr/bin/env python3
"""The two approved Group 4 model configurations, frozen for the OOF rebuild.

Only the configurations selected by the historical Group 4 run are present
(`lr_C1.0` and `gb_lr0.10_leaves31`). No grid, no search and no tuning: the rebuild is a
reproduction, not a model-selection exercise.

Parameter values are copied from `modelling/train.py` (SHA-256
`e9a6f8f78284326a2d42628720c48d24d2c05e89016cd9022494ef2a6e239647`) and are recorded in
`MODEL_CONFIGURATIONS` so the execution manifest can carry them verbatim.
"""

from __future__ import annotations

from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import FunctionTransformer

import preprocess as pp

SEED = pp.SEED

FAMILIES = ("gradient_boosted", "logistic")

MODEL_CONFIGURATIONS = {
    "logistic": {
        "config_name": "lr_C1.0",
        "estimator": "LogisticRegression",
        "params": {
            "C": 1.0,
            "solver": "liblinear",
            "class_weight": "balanced",
            "max_iter": 1000,
            "random_state": SEED,
        },
        "scale_numeric": True,
        "dense_adapter": False,
    },
    "gradient_boosted": {
        "config_name": "gb_lr0.10_leaves31",
        "estimator": "HistGradientBoostingClassifier",
        "params": {
            "learning_rate": 0.10,
            "max_leaf_nodes": 31,
            "max_iter": 100,
            "early_stopping": True,
            "validation_fraction": 0.1,
            "n_iter_no_change": 15,
            "l2_regularization": 1.0,
            "class_weight": "balanced",
            "random_state": SEED,
        },
        "scale_numeric": False,
        "dense_adapter": True,
    },
}


def make_estimator(family: str):
    """A fresh, unfitted estimator with the approved parameters."""
    if family == "logistic":
        return LogisticRegression(**MODEL_CONFIGURATIONS["logistic"]["params"])
    if family == "gradient_boosted":
        return HistGradientBoostingClassifier(**MODEL_CONFIGURATIONS["gradient_boosted"]["params"])
    raise SystemExit("unknown model family: %s" % family)


def build_pipeline(family: str, estimator, features, frame) -> Pipeline:
    """Sentinel conversion, approved preprocessing, optional dense adapter, model."""
    config = MODEL_CONFIGURATIONS[family]
    pipeline = pp.build_pipeline(features, frame, config["scale_numeric"], SEED)
    if config["dense_adapter"]:
        # Representation adapter only: the approved preprocessing statistics are unchanged;
        # the boosted model needs dense float32 input.
        pipeline.steps.append(("dense", FunctionTransformer(pp.dense_float32)))
    pipeline.steps.append(("model", estimator))
    return pipeline
