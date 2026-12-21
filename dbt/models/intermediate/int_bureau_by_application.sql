{{ config(materialized='ephemeral') }}

-- Independently aggregate bureau accounts to one row per current application.
-- No monetary total is computed here: summing across currencies is forbidden, and the
-- approved fact exposes counts only. NULL `credit_day_overdue` is unknown, not zero.
select
    load_run_id,
    sk_id_curr,
    count(*) as bureau_account_count,
    count(*) filter (where credit_active = 'Active') as bureau_active_count,
    count(*) filter (where credit_day_overdue > 0) as bureau_positive_dpd_count
from {{ ref('clean_bureau') }}
group by load_run_id, sk_id_curr
