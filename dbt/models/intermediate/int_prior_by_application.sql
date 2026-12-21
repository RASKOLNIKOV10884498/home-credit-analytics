{{ config(materialized='ephemeral') }}

-- Independently aggregate previous applications to one row per current application
-- before any join, so the application grain cannot fan out.
-- Canceled, Unused offer, unknown and NULL statuses stay in the total count but not
-- in the Approved+Refused decision denominator.
select
    load_run_id,
    sk_id_curr,
    count(*) as prior_application_count,
    count(*) filter (where name_contract_status = 'Approved') as prior_approved_count,
    count(*) filter (where name_contract_status = 'Refused') as prior_refused_count,
    count(*) filter (where name_contract_status in ('Approved', 'Refused')) as prior_decision_count
from {{ ref('clean_previous_application') }}
group by load_run_id, sk_id_curr
