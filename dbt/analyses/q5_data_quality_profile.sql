-- Q5: missingness profile for the analysis fields, by cohort.
-- Each row states its own scope and denominator. Empty source fields are counted as
-- missing; no sentinel value is converted or imputed here.
with base as (
    select
        cohort,
        name_contract_type,
        name_income_type,
        amt_income_total,
        amt_credit,
        amt_annuity,
        days_employed
    from {{ ref('clean_application') }}
    where load_run_id = {{ load_run_id() }}
),

unpivoted as (
    select cohort, 'name_contract_type' as column_name, name_contract_type::text as value from base
    union all
    select cohort, 'name_income_type', name_income_type::text from base
    union all
    select cohort, 'amt_income_total', amt_income_total::text from base
    union all
    select cohort, 'amt_credit', amt_credit::text from base
    union all
    select cohort, 'amt_annuity', amt_annuity::text from base
    union all
    select cohort, 'days_employed', days_employed::text from base
)

select
    cohort,
    column_name,
    count(*) as rows,
    count(*) filter (where value is null) as missing,
    round(count(*) filter (where value is null)::numeric / count(*), 6) as missing_share
from unpivoted
group by cohort, column_name
order by cohort, column_name
