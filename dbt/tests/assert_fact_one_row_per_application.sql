-- DQ-15: the application-grain fact must have exactly one row per application per run.
select
    load_run_id,
    sk_id_curr,
    count(*) as row_count
from {{ ref('fact_application_risk') }}
where load_run_id = {{ load_run_id() }}
group by load_run_id, sk_id_curr
having count(*) > 1
