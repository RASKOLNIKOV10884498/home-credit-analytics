{{ config(materialized='view', schema='clean', alias='application') }}

-- Source grain: one row per current application per run.
-- Every source and lineage column is exposed unchanged. No cleaning, sentinel
-- conversion, imputation or derived column is applied here.
select *
from {{ source('stg', 'application') }}
