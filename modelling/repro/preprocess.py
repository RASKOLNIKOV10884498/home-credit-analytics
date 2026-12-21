#!/usr/bin/env python3
"""Approved preprocessing pipeline, vendored for the reproducible OOF rebuild.

This is a faithful copy of the approved implementation in `modelling/pipeline.py`
(SHA-256 `661e4ae97d530af94023771a046f0338dc9b13c3f9157a51a1b24365c5c26cb8`), restricted to
the preprocessing contract: sentinel conversion, median imputation with missing indicators,
standardisation for the logistic model only, constant fill plus one-hot encoding for
low-cardinality categoricals, and cross-fitted target encoding for high-cardinality
categoricals.

Vendored rather than imported because the historical module is untracked: the committed
package must define its own computation. The semantics are unchanged. One deliberate
difference is documented in `run_oof.py`: the numeric/low/high cardinality grouping is
derived from the **outer training population** rather than from the whole training
partition, which is stricter and cannot leak held-out information.

Nothing here fits a model or computes a performance metric.
"""

from __future__ import annotations

import hashlib
import pickle

import numpy as np
import pandas as pd
from sklearn.base import BaseEstimator, TransformerMixin
from sklearn.compose import ColumnTransformer
from sklearn.impute import SimpleImputer
from sklearn.model_selection import KFold
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler, TargetEncoder

SEED = 20261108
MAX_ONEHOT_CARDINALITY = 20
SENTINEL_DAYS_EMPLOYED = 365243
EVALUATION_ONLY = ("code_gender", "name_family_status", "name_education_type", "days_birth")


def dense_float32(matrix):
    """Dense float32 representation for estimators that reject sparse input."""
    if hasattr(matrix, "toarray"):
        return matrix.toarray().astype("float32", copy=False)
    return np.asarray(matrix, dtype="float32")


class SentinelConverter(BaseEstimator, TransformerMixin):
    """Apply the approved sentinel and invalid-value rules. Idempotent."""

    def __init__(self, days_employed_sentinel: int = SENTINEL_DAYS_EMPLOYED):
        self.days_employed_sentinel = days_employed_sentinel

    def fit(self, X, y=None):
        self.n_features_in_ = X.shape[1]
        return self

    def transform(self, X):
        out = X.copy()
        counts = {}

        if "days_employed" in out.columns:
            mask = out["days_employed"] == self.days_employed_sentinel
            counts["days_employed_sentinel_rows"] = int(mask.sum())
            if "days_employed_is_sentinel" not in out.columns:
                out["days_employed_is_sentinel"] = mask.astype("int8")
            out.loc[mask, "days_employed"] = np.nan

        for column in ("amt_annuity", "amt_income_total"):
            if column in out.columns:
                bad = out[column] <= 0
                counts["%s_nonpositive_rows" % column] = int(bad.sum())
                out.loc[bad, column] = np.nan

        self.transform_counts_ = counts
        return out


def column_groups(features, df, max_cardinality: int = MAX_ONEHOT_CARDINALITY):
    numeric, low_card, high_card = [], [], []
    for column in features:
        if pd.api.types.is_numeric_dtype(df[column]):
            numeric.append(column)
        elif df[column].nunique(dropna=True) <= max_cardinality:
            low_card.append(column)
        else:
            high_card.append(column)
    return numeric, low_card, high_card


def build_preprocessor(features, df, scale_numeric: bool, seed: int = SEED):
    numeric, low_card, high_card = column_groups(features, df)
    numeric_steps = [("impute", SimpleImputer(strategy="median", add_indicator=True))]
    if scale_numeric:
        numeric_steps.append(("scale", StandardScaler()))

    transformers = [("numeric", Pipeline(numeric_steps), numeric)]
    if low_card:
        transformers.append(("categorical_onehot", Pipeline([
            ("fill", SimpleImputer(strategy="constant", fill_value="MISSING")),
            ("encode", OneHotEncoder(handle_unknown="ignore", sparse_output=True)),
        ]), low_card))
    if high_card:
        transformers.append(("categorical_target", Pipeline([
            ("fill", SimpleImputer(strategy="constant", fill_value="MISSING")),
            ("encode", TargetEncoder(
                cv=KFold(n_splits=5, shuffle=True, random_state=seed), smooth="auto")),
        ]), high_card))

    return ColumnTransformer(transformers, remainder="drop", sparse_threshold=1.0)


def build_pipeline(features, df, scale_numeric: bool, seed: int = SEED) -> Pipeline:
    return Pipeline([
        ("sentinel", SentinelConverter()),
        ("preprocess", build_preprocessor(features, df, scale_numeric, seed)),
    ])


def fitted_fingerprint(pipeline: Pipeline) -> str:
    """Hash of every fitted statistic, so 'fitted on these rows' is checkable."""
    pre = pipeline.named_steps["preprocess"]
    digest = hashlib.sha256()
    for name, transformer, _columns in pre.transformers_:
        if name == "remainder":
            continue
        for step_name, step in transformer.steps:
            for attribute in ("statistics_", "indicator_", "categories_", "encodings_",
                              "mean_", "var_", "scale_"):
                if hasattr(step, attribute):
                    digest.update(name.encode())
                    digest.update(step_name.encode())
                    digest.update(attribute.encode())
                    digest.update(pickle.dumps(getattr(step, attribute)))
    return digest.hexdigest()
