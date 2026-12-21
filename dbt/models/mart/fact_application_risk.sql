{{ config(materialized='view', schema='mart', alias='fact_application_risk') }}

-- One row per current application per run. Previous and bureau branches are each
-- aggregated independently before the left joins, so the application grain cannot
-- fan out. Missing histories yield zero counts plus an explicit coverage flag; no
-- missing monetary value is imputed.
select
    a.load_run_id,
    a.sk_id_curr,
    a.cohort,
    a.target,
    coalesce(p.prior_application_count, 0) as prior_application_count,
    coalesce(p.prior_approved_count, 0) as prior_approved_count,
    coalesce(p.prior_refused_count, 0) as prior_refused_count,
    coalesce(p.prior_decision_count, 0) as prior_decision_count,
    case
        when coalesce(p.prior_decision_count, 0) = 0 then null
        else p.prior_refused_count::numeric / p.prior_decision_count
    end as prior_refusal_share,
    coalesce(b.bureau_account_count, 0) as bureau_account_count,
    coalesce(b.bureau_active_count, 0) as bureau_active_count,
    coalesce(b.bureau_positive_dpd_count, 0) as bureau_positive_dpd_count,
    (p.prior_application_count is not null) as has_previous_history,
    (b.bureau_account_count is not null) as has_bureau_history,
    '{{ analysis_definition_version() }}'::text as analysis_definition_version
from {{ ref('clean_application') }} a
left join {{ ref('int_prior_by_application') }} p
    on p.load_run_id = a.load_run_id
   and p.sk_id_curr = a.sk_id_curr
left join {{ ref('int_bureau_by_application') }} b
    on b.load_run_id = a.load_run_id
   and b.sk_id_curr = a.sk_id_curr
