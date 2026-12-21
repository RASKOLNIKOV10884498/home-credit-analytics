-- Q3: prior-application history and refusal patterns against the observed outcome.
-- The prior branch was aggregated once per current application before the join; the
-- refusal share is NULL, not zero, when there is no Approved/Refused decision.
with base as (
    select
        target,
        prior_application_count,
        prior_decision_count,
        prior_refusal_share
    from {{ ref('fact_application_risk') }}
    where load_run_id = {{ load_run_id() }}
      and cohort = 'train'
      and target is not null
)

select
    case
        when prior_application_count = 0 then 'no_supplied_history'
        when prior_decision_count = 0 then 'history_without_decision'
        else 'history_with_decision'
    end as history_group,
    count(*) as applications,
    count(*) filter (where target = 1) as positives,
    round(count(*) filter (where target = 1)::numeric / count(*), 6) as observed_event_rate,
    round(avg(prior_refusal_share), 6) as mean_refusal_share
from base
group by 1
order by 1
