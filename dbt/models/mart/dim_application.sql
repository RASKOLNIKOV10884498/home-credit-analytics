{{ config(materialized='view', schema='mart', alias='dim_application') }}

-- One row per current application per run: a narrow descriptive dimension of source
-- applications, not a customer entity. No surrogate person key is introduced.
-- `age_years_approx` is deliberately omitted until the valid-offset rule is approved.
select
    load_run_id,
    sk_id_curr,
    cohort,
    name_contract_type,
    name_income_type,
    name_education_type,
    name_housing_type,
    amt_income_total,
    amt_credit,
    amt_annuity
from {{ ref('clean_application') }}
