-- Q2: credit-to-income and annuity-to-income ratios by observed outcome.
-- Ratios are computed only with a positive denominator; missing and invalid
-- denominators are counted separately rather than converted to zero.
with base as (
    select
        target,
        amt_income_total,
        amt_credit,
        amt_annuity
    from {{ ref('clean_application') }}
    where load_run_id = {{ load_run_id() }}
      and cohort = 'train'
      and target is not null
)

select
    target,
    count(*) as applications,
    count(*) filter (where amt_income_total is null or amt_income_total <= 0) as invalid_income,
    round(percentile_cont(0.5) within group (
        order by amt_credit / case when amt_income_total > 0 then amt_income_total end)::numeric, 6) as median_credit_to_income,
    round(percentile_cont(0.5) within group (
        order by amt_annuity / case when amt_income_total > 0 then amt_income_total end)::numeric, 6) as median_annuity_to_income
from base
group by target
order by target
