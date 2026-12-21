"""Run the four-file loader and dbt in a private, temporary PostgreSQL cluster."""
import csv
from contextlib import closing
import psycopg2
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests"), str(ROOT / "modelling")]
from home_credit_analytics import db, loader, source_contracts as sc
from support import row_tokens
import extract


def inputs(directory):
    cases = [
        (sc.APPLICATION_TRAIN, [{"SK_ID_CURR": str(i), "TARGET": str(i % 2),
                                 "AMT_INCOME_TOTAL": "-1" if i == 1 else "50",
                                 "DAYS_EMPLOYED": "365243" if i == 1 else "-30"}
                                for i in (1, 2, 3)]),
        (sc.APPLICATION_TEST, [{"SK_ID_CURR": str(i)} for i in (4, 5)]),
        (sc.PREVIOUS_APPLICATION, [
            {"SK_ID_CURR": "1", "DAYS_DECISION": "-14", "NAME_CONTRACT_STATUS": status}
            for status in ("Approved", "Refused", "Canceled")]),
        (sc.BUREAU, [{"SK_ID_CURR": "1", "DAYS_CREDIT": "-10", "CREDIT_DAY_OVERDUE": days}
                     for days in ("0", "8")]),
    ]
    paths = {}
    for role, records in cases:
        path = directory / role.filename
        with path.open("w", newline="") as stream:
            writer = csv.writer(stream, lineterminator="\n")
            writer.writerow(role.header)
            for i, overrides in enumerate(records, 1):
                writer.writerow(row_tokens(role, i, overrides))
        paths[role.filename] = str(path)
    return paths


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def exercise(tmp):
    def run(*args):
        subprocess.run(args, check=True, cwd=tmp)

    admin = "homecredit_app"
    run("createdb", "-U", admin, "homecredit")
    for path in [*sorted((ROOT / "db/migrations").glob("*.sql")), ROOT / "demo/transform.sql"]:
        role = "homecredit_migrator" if path.name.startswith("0001b") else admin
        run("psql", "-Xq", "-v", "ON_ERROR_STOP=1", "-U", role, "-d", "homecredit", "-f", path)

    connection = db.Database([], "homecredit", "homecredit_loader")
    files = inputs(tmp)
    ingestion = loader.IngestionRun(connection, "synthetic-demo")
    report = ingestion.run(files)
    require(report.closed == "closed" and len(report.files) == 4 and
            all(f.state == "loaded" for f in report.files), str(report))
    run_id = int(report.load_run_id)
    status = connection.query(
        f"SELECT load_status,active_for_reporting FROM audit.load_run WHERE load_run_id={run_id}"
    ).strip()
    require(status == "validated|f", status)
    print("Four files loaded. Run validated and inactive for reporting.", flush=True)

    try:
        ingestion.run(files)
    except loader.AlreadyIngested:
        require(connection.query("SELECT count(*) FROM audit.load_run").strip() == "1",
                "Duplicate load run created")
    else:
        raise RuntimeError("Duplicate manifest accepted")
    print("Duplicate refused. One load run remains.", flush=True)

    profile = {"type": "postgres", "host": str(tmp), "port": 5432, "user": "homecredit_transform",
               "password": "", "dbname": "homecredit", "schema": "mart", "threads": 1}
    (tmp / "profiles.yml").write_text(json.dumps(
        {"home_credit": {"target": "demo", "outputs": {"demo": profile}}}))
    project = ROOT / "dbt"
    variables = {"load_run_id": run_id,
                 "analysis_definition_version": (project / "analysis_definition_version.txt").read_text().strip()}
    options = ["--project-dir", project, "--profiles-dir", tmp,
        "--vars", json.dumps(variables), "--target-path", tmp / "target", "--log-path", tmp / "logs"]
    run("dbt", "build", *options)
    run("dbt", "compile", "--select", "resource_type:analysis", *options)
    verify_features(tmp, run_id)
    analyst = db.Database([], "homecredit", "homecredit_transform")
    result = analyst.query(f"""
        SELECT count(*), count(target), sum(prior_application_count), sum(bureau_account_count),
            count(*) FILTER (WHERE sk_id_curr=1 AND prior_decision_count=2
                AND prior_refusal_share=0.5 AND bureau_positive_dpd_count=1),
            count(*) FILTER (WHERE NOT has_previous_history AND NOT has_bureau_history
                AND prior_refusal_share IS NULL)
        FROM mart.fact_application_risk WHERE load_run_id={run_id}
    """).strip()
    require(result == "5|3|3|2|1|4", result)
    print("PASS: 5 application rows, 3 labelled. Three prior applications and two bureau accounts")
    print("join to one application. Refusal share is 1/2. Four applications lack both histories.")


def verify_features(tmp, run_id):
    """Exercise the extraction boundary without producing a model or writing predictions."""
    with closing(psycopg2.connect(host=str(tmp), port=5432, dbname="homecredit",
                                  user="homecredit_transform")) as conn:
        conn.set_session(readonly=True)
        with conn.cursor() as cur:
            queries = sorted((tmp / "target/compiled/home_credit/analyses").glob("*.sql"))
            require(len(queries) == 5, f"Expected five compiled analyses, found {queries}")
            for query in queries:
                cur.execute(query.read_text())
                results = cur.fetchall()
                require(results, query.name)
                if query.name.startswith("q2_"):
                    row = next(r for r in results if r[0] == 1)
                    require(tuple(row[1:]) == (2, 1, 0.25, 0.25), f"Income check failed: {row}")
            # Exercise both schema checks with deliberately invalid in-memory rows.
            for test, fixture, violations in [
                ("assert_money_columns_numeric",
                 "('clean','application','amt_credit','text'),"
                 "('clean','application','amt_annuity','numeric'),"
                 "('clean','application','amt_goods_price','numeric'),"
                 "('clean','application','amt_req_credit_bureau_mon','integer')",
                 {"amt_credit", "amt_income_total"}),
                ("assert_fact_has_no_cross_currency_sum",
                 "('mart','fact_application_risk','amt_total','numeric'),"
                 "('mart','fact_application_risk','balance_sum','numeric'),"
                 "('mart','fact_application_risk','prior_decision_count','bigint')",
                 {"amt_total", "balance_sum"}),
            ]:
                sql = (ROOT / "dbt/tests" / (test + ".sql")).read_text()
                fake = f"(SELECT * FROM (VALUES {fixture}) AS sample(table_schema,table_name,column_name,data_type))"
                cur.execute(sql.replace("information_schema.columns", fake))
                index = [d.name for d in cur.description].index("column_name")
                require({r[index] for r in cur.fetchall()} == violations, test)
            extract.verify_run(cur, run_id)
            extract.verify_relations(cur)
            extract.timing_guards(cur, run_id)
            columns = extract.column_inventory(cur, "clean", "application")
            skip = (set(extract.EXCLUDED) - set(extract.EVALUATION_ONLY)) | set(extract.FROM_DIMENSION)
            frames = extract.load_frames(cur, run_id, [c for c, _ in columns if c not in skip])
    frame, counts = extract.build_dataset(frames)
    features = extract.feature_columns(frame)
    require(len(frame) == 5 and len(features) == extract.EXPECTED_FEATURES, "Feature shape changed")
    require(not set(features).intersection(extract.EXCLUDED), "Excluded feature found")
    require(counts["days_employed_sentinel_rows"] == 1 and
            counts["amt_income_total_nonpositive_rows"] == 1, "Invalid values not flagged")
    print("Five analyses executed. Verified 127 candidate features, exclusions and timing guards.")


def main():
    for binary in ("initdb", "pg_ctl", "psql", "createdb", "dbt"):
        require(shutil.which(binary), f"Missing {binary} on PATH")
    with tempfile.TemporaryDirectory(prefix="hc-", dir="/tmp") as folder:
        tmp = Path(folder)
        data = tmp / "cluster"
        for key in list(os.environ):
            if key.startswith(("PG", "DBT_")):
                del os.environ[key]
        os.environ.update(PGHOST=folder, PGPORT="5432", PSQLRC=os.devnull,
                          DBT_SEND_ANONYMOUS_USAGE_STATS="false")
        subprocess.run(["initdb", "-D", data, "-U", "homecredit_app", "--no-locale",
                        "-E", "UTF8", "--auth-local=trust", "--auth-host=reject"], check=True)
        subprocess.run(["pg_ctl", "-D", data, "-l", tmp / "postgres.log",
                        "-o", f"-k {folder} -c listen_addresses='' -p 5432", "-w", "start"], check=True)
        try:
            exercise(tmp)
        finally:
            subprocess.run(["pg_ctl", "-D", data, "-m", "fast", "-w", "stop"], check=True)


if __name__ == "__main__":
    main()
