{{ config(materialized='view', schema='clean', alias='bureau') }}

-- Source grain: one row per bureau account per run.
-- Every source and lineage column is exposed unchanged; monetary values keep
-- their source NUMERIC precision and currency code.
select *
from {{ source('stg', 'bureau') }}
