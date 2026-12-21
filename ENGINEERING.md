# Home Credit engineering guide

[Dashboard](https://raskolnikov10884498.github.io/home-credit-analytics/) · [Run the demo](#run-the-demo) · [Model validation](modelling/README.md) · [Automated checks](.github/workflows/engineering.yml)

## Why the application key matters

Suppose one applicant has three previous applications and two bureau accounts. Joining both histories directly produces six combinations. It would overstate the number of applications, change the weight of that applicant in the event rate and distort the review queue.

The [working example](demo/warehouse.py) loads five fictional applications. It assigns all five history records to the first application. The warehouse must return exactly five fact rows, including four without history. The first row must show three prior applications, two bureau accounts and one overdue account. One approval, one refusal and one cancellation give a refusal share of **1/2** because only two decisions were made.

## Architecture

```mermaid
flowchart TD
    A["Train and test applications"] --> L["Python loader"]
    P["Previous applications"] --> L
    B["Bureau accounts"] --> L
    L --> S["PostgreSQL staging"]
    L --> R["Audit ledger and reconciliation"]
    R --> G{"Validated and inactive?"}
    S --> G
    G -->|Yes| C["dbt clean views"]
    G -->|No| X["Stop before transformation"]
    C --> D["Application dimension"]
    C --> H["Aggregate each history independently"]
    H --> F["Risk fact per run and application"]
    C --> F
    D --> Q["Five SQL analyses"]
    F --> Q
    D --> E["Read-only feature extraction"]
    F --> E
    C --> E
    E -. Private inputs required .-> V["Five-fold model comparison"]
    V --> M["Aggregate validation metrics"]
    Q --> A1["Descriptive analysis"]
    M --> W["Executive Decision Centre"]
    A1 --> W
```

The public demo ends at the SQL analyses and feature checks. The [published dashboard](portfolio/index.html) contains aggregates from the historical project. The synthetic run never replaces that file.

## Trace a load

1. [Source contracts](src/home_credit_analytics/source_contracts.py) define header order, column types, keys and cohort rules. The [DDL generator](tools/generate_staging_ddl.py) derives the staging migration from the same definitions.
2. [Source discovery](src/home_credit_analytics/sources.py) identifies the four files. The [loader](src/home_credit_analytics/loader.py) takes a project lock and records the manifest before streaming records through PostgreSQL COPY. Each file and its completion event share a transaction.
3. The [audit tables](db/migrations/0002a_audit_tables.sql) record attempts and file state. [Reconciliation](src/home_credit_analytics/reconciliation.py) compares parsed records with staged rows and lineage. A repeated manifest must leave one run in the ledger.
4. The [dbt precondition](dbt/macros/check_run_ready.sql) requires a validated, inactive run, four loaded files and no open or uncertain admission. Validation leaves reporting inactive.
5. [Prior decisions](dbt/models/intermediate/int_prior_by_application.sql) and [bureau accounts](dbt/models/intermediate/int_bureau_by_application.sql) are reduced separately. The [risk fact](dbt/models/mart/fact_application_risk.sql) joins both summaries on `load_run_id` and `sk_id_curr`. Missing histories retain explicit flags. An undefined refusal share remains null.

## Business questions

| Question | SQL and interpretation |
| --- | --- |
| Where is recorded difficulty concentrated? | [Event rates](dbt/analyses/q1_labelled_event_rate.sql) use labelled records and retain group counts. |
| How does repayment burden vary by outcome? | [Affordability](dbt/analyses/q2_affordability_ratios.sql) excludes nonpositive income from the medians and reports invalid counts. |
| How does prior refusal relate to difficulty? | [Prior decisions](dbt/analyses/q3_prior_application_refusal.sql) separates absent history from history without a decision. |
| What changes when a bureau record shows overdue days? | [Bureau history](dbt/analyses/q4_bureau_overdue.sql) separates missing reports and reports with no positive overdue days. |
| Which fields need quality checks? | [Missingness](dbt/analyses/q5_data_quality_profile.sql) reports counts and denominators by cohort. |

## Run the demo

Use a non-root account on Linux or macOS, Python 3.12 and PostgreSQL 16 or 17. Put `initdb`, `pg_ctl`, `createdb` and `psql` on PATH. No running database or Kaggle download is needed. The loader retains its admission checks, including 20 GiB of free disk and 1 GiB of free memory. The generated data occupies only a small fraction of that space.

From the repository root, run the dependency-free loader tests first.

```sh
PYTHONPATH=src python3 -m unittest discover -s tests
```

Three optional comparisons with original CSV headers skip unless you set `HCA_HEADER_DIR`. To check the full example, create an isolated environment.

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r demo/requirements.txt
python demo/warehouse.py
(cd modelling/repro && python -m unittest test_contract)
(cd portfolio && python -m unittest test_build)
```

The script creates a temporary cluster using a private Unix socket with TCP disabled. It applies the [five migrations](db/migrations) in filename order and grants the [demo transformation role](demo/transform.sql) read access to the relevant staging and audit tables. It runs as the loader and transformation roles for their respective stages. The script stops the cluster and removes the temporary workspace on exit. It does not use the root Compose service.

## Expected evidence

| Check | Expected result |
| --- | --- |
| Ingestion | Four generated files, one validated inactive run, identical retry refused |
| Transformation | Five views, two intermediate models compiled inline, 43 dbt data tests |
| Analysis | All five queries return results. Negative income is counted and excluded from both ratio medians |
| Schema | Four required monetary columns remain numeric. Bureau inquiry counts remain integers. Invalid schema examples trigger both checks |
| Feature extraction | Five rows and 127 candidate features with label, identifiers and evaluation-only columns excluded |

A five-row example deliberately contains constant columns. It exercises joins, timing checks, exclusions and sentinel conversion. Full-dataset checks such as population totals and constant-feature rejection belong to the private extraction procedure.

## Publication boundaries

The public source covers the completed ingestion, transformation and modelling stages. Some original comments refer to internal design records or task numbers. This guide documents the public execution path. The PostgreSQL schema checks use explicit monetary names and literal prefix and suffix comparisons. The affordability query uses positive denominators. These corrections are tested on generated records. The historical dashboard figures have not been recalculated.

No original CSV files, database dumps, individual predictions, fitted models, fold manifest or deployment credentials are needed for the public checks. Only the standalone dashboard is served by the [Pages workflow](.github/workflows/pages.yml).
