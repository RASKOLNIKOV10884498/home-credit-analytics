-- Q4: bureau account counts and overdue indicators against the observed outcome.
-- Counts only: no debt or overdue sum is computed, because the source carries no
-- approved cross-currency units policy.
with base as (
    select
        target,
        bureau_account_count,
        bureau_active_count,
        bureau_positive_dpd_count
    from {{ ref('fact_application_risk') }}
    where load_run_id = {{ load_run_id() }}
      and cohort = 'train'
      and target is not null
)

select
    case
        when bureau_account_count = 0 then 'no_supplied_bureau'
        when bureau_positive_dpd_count > 0 then 'any_positive_overdue'
        else 'bureau_without_overdue'
    end as bureau_group,
    count(*) as applications,
    count(*) filter (where target = 1) as positives,
    round(count(*) filter (where target = 1)::numeric / count(*), 6) as observed_event_rate,
    round(avg(bureau_account_count), 4) as mean_accounts,
    round(avg(bureau_active_count), 4) as mean_active_accounts
from base
group by 1
order by 1
