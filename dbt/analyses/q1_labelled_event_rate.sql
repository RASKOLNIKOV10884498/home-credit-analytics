-- Q1: labelled observed payment-difficulty rate by contract and income type.
-- Train cohort only; test rows have no observed outcome and never enter the denominator.
-- Compiled by dbt, executed read-only by tools/run_analyses.py (task 8.2).
--
-- The descriptive attributes live in `mart.dim_application`, not in the fact: the fact
-- carries measures and the run key only. The join is on the full grain
-- (load_run_id, sk_id_curr), so it is one-to-one and cannot change the denominator.
with base as (
    select
        d.name_contract_type,
        d.name_income_type,
        f.target
    from {{ ref('fact_application_risk') }} f
    join {{ ref('dim_application') }} d
        on d.load_run_id = f.load_run_id
       and d.sk_id_curr = f.sk_id_curr
    where f.load_run_id = {{ load_run_id() }}
      and f.cohort = 'train'
      and f.target is not null
)

select
    coalesce(name_contract_type, '(missing)') as name_contract_type,
    coalesce(name_income_type, '(missing)') as name_income_type,
    count(*) as applications,
    count(*) filter (where target = 1) as positives,
    round(count(*) filter (where target = 1)::numeric / count(*), 6) as observed_event_rate
from base
group by 1, 2
order by 1, 2
