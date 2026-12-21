#!/usr/bin/env python3
"""Read-only extraction of the modelling dataset (credit-risk-modelling tasks 1.2-1.3).

Reads exactly five approved relations for one explicit, validated ingestion run and writes
a reproducible Parquet dataset plus its metadata outside the database.

Extraction contract:

  * the run is always explicit (`--load-run-id`) and must be `validated` and inactive;
  * the session is READ ONLY, so PostgreSQL refuses any write;
  * only `clean.application`, `clean.previous_application`, `clean.bureau`,
    `mart.dim_application` and `mart.fact_application_risk` are queried;
  * historical rows must satisfy `days_decision <= 0` / `days_credit <= 0`; the guarded
    aggregates are recomputed from the branches and must equal the published fact;
  * `target`, `cohort`, identifiers, lineage columns and protected attributes are never
    features; protected attributes are retained only as evaluation columns;
  * `days_employed = 365243` becomes missing with an indicator, non-positive annuity and
    income become missing;
  * the labelled and unlabelled populations are written to separate files.

Usage:

    ~/.venvs/home-credit-models/bin/python modelling/extract.py --load-run-id 1

The credential is read literally from the owner-controlled file and never printed.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import platform
import sys
from typing import Dict, List, Tuple

import numpy as np
import pandas as pd

TOOL_VERSION = "1.0.0"

RELATIONS = (
    "clean.application",
    "clean.previous_application",
    "clean.bureau",
    "mart.dim_application",
    "mart.fact_application_risk",
)

# Columns that must never be model inputs, with the reason recorded in the metadata.
EXCLUDED: Dict[str, str] = {
    "sk_id_curr": "identifier; join key only",
    "target": "label; the outcome being predicted",
    "cohort": "dataset membership (train/test file); using it would leak the split",
    "load_run_id": "lineage; run identity, not an applicant attribute",
    "source_file_id": "lineage; provenance",
    "source_row_number": "lineage; provenance",
    "analysis_definition_version": "constant; not an applicant attribute",
    "code_gender": "protected attribute; evaluation-only per design section 8",
    "name_family_status": "protected attribute; evaluation-only per design section 8",
    "name_education_type": "protected attribute; evaluation-only per design section 8",
    "days_birth": "age proxy; age band is evaluation-only per design section 8",
}

# Sourced from mart.dim_application so the dimension has a real role and the columns are
# not duplicated between the two relations.
FROM_DIMENSION = (
    "name_contract_type",
    "name_income_type",
    "name_housing_type",
    "amt_income_total",
    "amt_credit",
    "amt_annuity",
)

EVALUATION_ONLY = ("code_gender", "name_family_status", "name_education_type", "days_birth")

FACT_FEATURES = (
    "prior_application_count",
    "prior_approved_count",
    "prior_refused_count",
    "prior_decision_count",
    "prior_refusal_share",
    "bureau_account_count",
    "bureau_active_count",
    "bureau_positive_dpd_count",
    "has_previous_history",
    "has_bureau_history",
)

SENTINEL_DAYS_EMPLOYED = 365243
# Documented acceptance counts for the unchanged run-1 inputs (task 2.1). Other runs are
# not asserted against these; they are reported as measured.
RUN1_EXPECTED = {"total": 356255, "labelled": 307511, "positives": 24825, "unlabelled": 48744}

EXPECTED_APPLICATION_COLUMNS = 126   # 6 lineage/label + 120 source attributes
EXPECTED_FEATURES = 127              # 110 application + 6 dimension + 10 fact + 1 indicator


def read_credential(path: str) -> str:
    """Read the password literally: one non-empty line, never sourced or evaluated."""
    with open(path, "r", encoding="utf-8") as handle:
        values = [line.rstrip("\n") for line in handle if line.strip()]
    if len(values) != 1:
        raise SystemExit("credential file %s must hold exactly one non-empty line" % path)
    return values[0]


def connect(args, password: str):
    import psycopg2

    conn = psycopg2.connect(
        host=args.host, port=args.port, dbname=args.dbname, user=args.user,
        password=password, connect_timeout=10, application_name="hca-modelling-extract",
        options="-c statement_timeout=%d" % args.statement_timeout_ms,
    )
    conn.set_session(readonly=True, autocommit=False)
    return conn


def verify_run(cur, run_id: int) -> dict:
    cur.execute(
        "SELECT load_status, active_for_reporting, source_manifest_sha256 "
        "FROM audit.load_run WHERE load_run_id = %s", (run_id,))
    row = cur.fetchone()
    if row is None:
        raise SystemExit("run %d does not exist; nothing extracted" % run_id)
    status, active, manifest = row
    if status != "validated":
        raise SystemExit("run %d has status %r; only a validated run may be extracted"
                         % (run_id, status))
    if active:
        raise SystemExit("run %d is active for reporting; extraction refused" % run_id)
    return {"load_run_id": run_id, "load_status": status,
            "active_for_reporting": bool(active), "source_manifest_sha256": manifest}


def fetch_definition_version(cur, run_id: int) -> str:
    """The reviewed analytical definition version carried by the built relations."""
    cur.execute(
        "SELECT DISTINCT analysis_definition_version FROM mart.fact_application_risk "
        "WHERE load_run_id = %s", (run_id,))
    values = [row[0] for row in cur.fetchall()]
    if len(values) != 1 or values[0] is None:
        raise SystemExit(
            "expected exactly one analysis_definition_version for run %d; got %r"
            % (run_id, values))
    return values[0]


def verify_relations(cur) -> List[str]:
    cur.execute(
        "SELECT table_schema || '.' || table_name FROM information_schema.tables "
        "WHERE (table_schema, table_name) IN "
        "(('clean','application'),('clean','previous_application'),('clean','bureau'),"
        " ('mart','dim_application'),('mart','fact_application_risk'))")
    present = sorted(row[0] for row in cur.fetchall())
    if present != sorted(RELATIONS):
        raise SystemExit("approved relations missing: %r" % (set(RELATIONS) - set(present)))
    return present


def column_inventory(cur, schema: str, table: str) -> List[Tuple[str, str]]:
    cur.execute(
        "SELECT column_name, data_type FROM information_schema.columns "
        "WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position",
        (schema, table))
    return [(row[0], row[1]) for row in cur.fetchall()]


def timing_guards(cur, run_id: int) -> dict:
    """Historical rows must not post-date the application."""
    cur.execute("SELECT count(*) FROM clean.previous_application "
                "WHERE load_run_id = %s AND days_decision > 0", (run_id,))
    prior_bad = cur.fetchone()[0]
    cur.execute("SELECT count(*) FROM clean.bureau "
                "WHERE load_run_id = %s AND days_credit > 0", (run_id,))
    bureau_bad = cur.fetchone()[0]

    # Recompute the aggregates from the branches with the guard applied and require them
    # to equal the published fact. Equality proves the fact carries no future-dated row.
    cur.execute("""
        WITH p AS (
            SELECT sk_id_curr,
                   count(*) AS n,
                   count(*) FILTER (WHERE name_contract_status = 'Approved') AS approved,
                   count(*) FILTER (WHERE name_contract_status = 'Refused') AS refused,
                   count(*) FILTER (WHERE name_contract_status IN ('Approved','Refused')) AS decided
            FROM clean.previous_application
            WHERE load_run_id = %s AND days_decision <= 0
            GROUP BY sk_id_curr
        ), b AS (
            SELECT sk_id_curr,
                   count(*) AS n,
                   count(*) FILTER (WHERE credit_active = 'Active') AS active,
                   count(*) FILTER (WHERE credit_day_overdue > 0) AS overdue
            FROM clean.bureau
            WHERE load_run_id = %s AND days_credit <= 0
            GROUP BY sk_id_curr
        )
        SELECT count(*) FROM mart.fact_application_risk f
        LEFT JOIN p ON p.sk_id_curr = f.sk_id_curr
        LEFT JOIN b ON b.sk_id_curr = f.sk_id_curr
        WHERE f.load_run_id = %s
          AND (coalesce(p.n,0) <> f.prior_application_count
            OR coalesce(p.approved,0) <> f.prior_approved_count
            OR coalesce(p.refused,0) <> f.prior_refused_count
            OR coalesce(p.decided,0) <> f.prior_decision_count
            OR coalesce(b.n,0) <> f.bureau_account_count
            OR coalesce(b.active,0) <> f.bureau_active_count
            OR coalesce(b.overdue,0) <> f.bureau_positive_dpd_count)
    """, (run_id, run_id, run_id))
    mismatch = cur.fetchone()[0]

    if prior_bad or bureau_bad:
        raise SystemExit(
            "timing guard violated: %d previous-application and %d bureau rows post-date "
            "the application; extraction refused" % (prior_bad, bureau_bad))
    if mismatch:
        raise SystemExit(
            "%d applications disagree between the guarded branch aggregates and the fact; "
            "extraction refused" % mismatch)
    return {"previous_application_future_rows": prior_bad,
            "bureau_future_rows": bureau_bad,
            "fact_aggregate_mismatches": mismatch}


def load_frames(cur, run_id: int, application_cols: List[str]) -> Dict[str, pd.DataFrame]:
    def fetch(sql: str) -> pd.DataFrame:
        cur.execute(sql, (run_id,))
        columns = [d[0] for d in cur.description]
        return pd.DataFrame.from_records(cur.fetchall(), columns=columns)

    app_select = ", ".join('"%s"' % c for c in application_cols)
    frames = {
        # sk_id_curr is selected as the join key only; `feature_columns` removes it.
        "application": fetch("SELECT sk_id_curr, %s FROM clean.application "
                             "WHERE load_run_id = %%s" % app_select),
        "dimension": fetch("SELECT sk_id_curr, %s FROM mart.dim_application "
                           "WHERE load_run_id = %%s" % ", ".join(FROM_DIMENSION)),
        "fact": fetch("SELECT sk_id_curr, target, cohort, %s FROM mart.fact_application_risk "
                      "WHERE load_run_id = %%s" % ", ".join(FACT_FEATURES)),
    }
    return frames


def to_numeric(df: pd.DataFrame) -> pd.DataFrame:
    """Decimal columns arrive as objects; convert to float64 for modelling and hashing."""
    for column in df.columns:
        if df[column].dtype == object:
            sample = df[column].dropna()
            if sample.empty:
                continue
            if all(isinstance(v, (int, float)) or hasattr(v, "as_tuple") for v in sample.head(50)):
                df[column] = pd.to_numeric(df[column], errors="coerce")
    return df


def build_dataset(frames: Dict[str, pd.DataFrame]) -> Tuple[pd.DataFrame, dict]:
    app, dim, fact = frames["application"], frames["dimension"], frames["fact"]

    df = app.merge(dim, on="sk_id_curr", how="inner", validate="one_to_one")
    df = df.merge(fact, on="sk_id_curr", how="inner", validate="one_to_one")
    if len(df) != len(app) or df["sk_id_curr"].duplicated().any():
        raise SystemExit("join did not preserve the application grain")

    df = to_numeric(df)

    sentinels = {}
    if "days_employed" in df.columns:
        mask = df["days_employed"] == SENTINEL_DAYS_EMPLOYED
        sentinels["days_employed_sentinel_rows"] = int(mask.sum())
        sentinels["days_employed_sentinel_share"] = round(float(mask.mean()), 6)
        df["days_employed_is_sentinel"] = mask.astype("int8")
        df.loc[mask, "days_employed"] = np.nan

    for column in ("amt_annuity", "amt_income_total"):
        if column in df.columns:
            bad = df[column] <= 0
            sentinels["%s_nonpositive_rows" % column] = int(bad.sum())
            df.loc[bad, column] = np.nan

    return df, sentinels


def feature_columns(df: pd.DataFrame) -> List[str]:
    """Explicit list: everything except keys, label, evaluation-only and excluded columns."""
    skip = set(EXCLUDED) | set(EVALUATION_ONLY) | {"target", "cohort", "sk_id_curr"}
    return [c for c in df.columns if c not in skip]


def assert_feature_hygiene(features: List[str], df: pd.DataFrame) -> None:
    forbidden = {
        "target", "cohort", "sk_id_curr", "sk_id_prev", "sk_id_bureau",
        "load_run_id", "source_file_id", "source_row_number",
        "analysis_definition_version",
    }
    bad = [f for f in features if f in forbidden or f.endswith("_id")]
    if bad:
        raise SystemExit("forbidden columns in feature list: %r" % bad)
    constants = [f for f in features if df[f].nunique(dropna=False) <= 1]
    if constants:
        raise SystemExit("constant columns in feature list: %r" % constants)


def assert_run1(counts: dict, run_id: int):
    """Fail the build when the unchanged run-1 inputs stop reconciling."""
    if run_id != 1:
        return None
    problems = ["%s=%d expected %d" % (k, counts[k], v)
                for k, v in RUN1_EXPECTED.items() if counts[k] != v]
    if problems:
        raise SystemExit("run-1 acceptance counts changed: %s" % "; ".join(problems))
    return {"checked": True, "expected": dict(RUN1_EXPECTED)}


def fingerprint(df: pd.DataFrame, columns: List[str]) -> str:
    """Content fingerprint over a fixed column order, independent of row order."""
    ordered = df.sort_values("sk_id_curr", kind="mergesort")
    digest = hashlib.sha256()
    for column in columns:
        series = ordered[column]
        digest.update(column.encode())
        if series.dtype == bool:
            digest.update(series.to_numpy(dtype="int8").tobytes())
        elif pd.api.types.is_numeric_dtype(series):
            digest.update(series.to_numpy(dtype="float64", na_value=np.nan).tobytes())
        else:
            payload = b"\x1f".join(b"" if v is None or (isinstance(v, float) and np.isnan(v))
                                   else str(v).encode() for v in series)
            digest.update(payload)
        digest.update(str(int(series.isna().sum())).encode())
    return digest.hexdigest()


def file_sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def software_versions() -> dict:
    import psycopg2
    import pyarrow
    import sklearn

    return {"python": platform.python_version(), "numpy": np.__version__,
            "pandas": pd.__version__, "pyarrow": pyarrow.__version__,
            "scikit_learn": sklearn.__version__, "psycopg2": psycopg2.__version__,
            "platform": platform.platform()}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--load-run-id", type=int, required=True)
    parser.add_argument("--output-dir", default=None)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5433)
    parser.add_argument("--dbname", default="homecredit")
    parser.add_argument("--user", default="homecredit_transform")
    parser.add_argument("--credential-file",
                        default=os.path.expanduser("~/.config/home-credit-analytics/dbt.env"))
    parser.add_argument("--statement-timeout-ms", type=int, default=600000)
    args = parser.parse_args(argv)

    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output_dir = args.output_dir or os.path.expanduser(
        "~/.config/home-credit-analytics/modelling-datasets/run-%d-%s"
        % (args.load_run_id, stamp))
    os.makedirs(output_dir, mode=0o700, exist_ok=True)
    os.chmod(output_dir, 0o700)

    password = os.environ.get("PGPASSWORD") or read_credential(args.credential_file)
    conn = connect(args, password)
    try:
        with conn.cursor() as cur:
            run = verify_run(cur, args.load_run_id)
            run["analysis_definition_version"] = fetch_definition_version(
                cur, args.load_run_id)
            relations = verify_relations(cur)
            app_inventory = column_inventory(cur, "clean", "application")
            if len(app_inventory) != EXPECTED_APPLICATION_COLUMNS:
                raise SystemExit(
                    "clean.application has %d columns, expected %d; the source schema changed"
                    % (len(app_inventory), EXPECTED_APPLICATION_COLUMNS))
            guards = timing_guards(cur, args.load_run_id)
            # Evaluation-only columns are selected so subgroup analysis is possible later,
            # but they are removed from the feature list by `feature_columns`.
            skip_for_select = set(EXCLUDED) - set(EVALUATION_ONLY)
            application_cols = [name for name, _ in app_inventory
                                if name not in skip_for_select and name not in FROM_DIMENSION]
            frames = load_frames(cur, args.load_run_id, application_cols)
            cur.execute("SELECT current_user || '|' || session_user")
            identity = cur.fetchone()[0]
            cur.execute("SELECT current_setting('transaction_read_only')")
            read_only = cur.fetchone()[0]
        conn.rollback()
    finally:
        conn.close()

    df, sentinels = build_dataset(frames)
    features = feature_columns(df)
    assert_feature_hygiene(features, df)
    if len(features) != EXPECTED_FEATURES:
        raise SystemExit("feature count %d, expected %d" % (len(features), EXPECTED_FEATURES))

    labelled = df[df["target"].notna()].copy()
    unlabelled = df[df["target"].isna()].copy()
    if len(labelled) + len(unlabelled) != len(df):
        raise SystemExit("population split lost rows")

    run1_assertion = assert_run1(
        {"total": len(df), "labelled": len(labelled),
         "positives": int(labelled["target"].sum()), "unlabelled": len(unlabelled)},
        args.load_run_id)

    keep = ["sk_id_curr", "target", "cohort"] + list(EVALUATION_ONLY) + features
    keep = [c for c in keep if c in df.columns]
    labelled_path = os.path.join(output_dir, "labelled.parquet")
    unlabelled_path = os.path.join(output_dir, "unlabelled.parquet")
    labelled[keep].to_parquet(labelled_path, index=False, compression="zstd")
    unlabelled[keep].to_parquet(unlabelled_path, index=False, compression="zstd")
    os.chmod(labelled_path, 0o600)
    os.chmod(unlabelled_path, 0o600)

    feature_list_path = os.path.join(output_dir, "features.txt")
    with open(feature_list_path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(features) + "\n")
    os.chmod(feature_list_path, 0o600)
    feature_hash = hashlib.sha256(("\n".join(features) + "\n").encode()).hexdigest()

    missing = {c: int(labelled[c].isna().sum()) for c in features
               if int(labelled[c].isna().sum()) > 0}

    metadata = {
        "dataset": {"name": "home-credit-modelling", "tool": "modelling/extract.py",
                    "tool_version": TOOL_VERSION, "created_utc": stamp,
                    "output_dir": output_dir},
        "source": dict(run, database=args.dbname, relations=relations,
                       gate_reads=["audit.load_run"],
                       gate_read_note="audit.load_run is read for the run gate only (status, "
                                      "reporting flag, manifest digest); no applicant data and "
                                      "no staging table is read from audit or stg",
                       identity=identity, transaction_read_only=read_only),
        "populations": {
            "total": int(len(df)),
            "labelled": int(len(labelled)),
            "unlabelled": int(len(unlabelled)),
            "positives": int(labelled["target"].sum()),
            "negatives": int((labelled["target"] == 0).sum()),
            "base_rate": round(float(labelled["target"].mean()), 6),
            "train_cohort": int((df["cohort"] == "train").sum()),
            "test_cohort": int((df["cohort"] == "test").sum()),
        },
        "features": {"count": len(features), "list_file": "features.txt",
                     "list_sha256": feature_hash, "constant_columns": []},
        "acceptance": run1_assertion,
        "evaluation_only": [c for c in EVALUATION_ONLY if c in df.columns],
        "excluded": EXCLUDED,
        "from_dimension": list(FROM_DIMENSION),
        "guards": guards,
        "sentinels": sentinels,
        "missing_values": {"features_with_missing": len(missing), "by_feature": missing},
        "fingerprints": {
            "logical_all": fingerprint(df, ["sk_id_curr", "target"] + features),
            "logical_labelled": fingerprint(labelled, ["sk_id_curr", "target"] + features),
            "logical_unlabelled": fingerprint(unlabelled, ["sk_id_curr", "target"] + features),
            "file_sha256": {"labelled.parquet": file_sha256(labelled_path),
                            "unlabelled.parquet": file_sha256(unlabelled_path),
                            "features.txt": file_sha256(feature_list_path)},
        },
        "software": software_versions(),
    }
    metadata_path = os.path.join(output_dir, "dataset.json")
    with open(metadata_path, "w", encoding="utf-8") as handle:
        json.dump(metadata, handle, indent=2)
        handle.write("\n")
    os.chmod(metadata_path, 0o600)

    print(json.dumps({k: metadata[k] for k in ("populations", "features", "sentinels",
                                               "guards", "fingerprints")}, indent=2))
    print("output_dir=%s" % output_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
