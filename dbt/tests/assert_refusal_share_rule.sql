-- Precision rule: prior_refusal_share is NULL exactly when the decision denominator is
-- zero, and otherwise equals refused / decision in decimal arithmetic.
select
    load_run_id,
    sk_id_curr,
    prior_decision_count,
    prior_refusal_share
from {{ ref('fact_application_risk') }}
where load_run_id = {{ load_run_id() }}
  and (
      (prior_decision_count = 0 and prior_refusal_share is not null)
      or (
          prior_decision_count > 0
          and prior_refusal_share is distinct from
              (prior_refused_count::numeric / nullif(prior_decision_count, 0))
      )
  )
