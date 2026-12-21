-- DQ-15: the fact row count must equal the application count for the explicit run.
with fact as (
    select count(*) as row_count
    from {{ ref('fact_application_risk') }}
    where load_run_id = {{ load_run_id() }}
),
application as (
    select count(*) as row_count
    from {{ ref('clean_application') }}
    where load_run_id = {{ load_run_id() }}
)
select fact.row_count as fact_rows, application.row_count as application_rows
from fact, application
where fact.row_count <> application.row_count
