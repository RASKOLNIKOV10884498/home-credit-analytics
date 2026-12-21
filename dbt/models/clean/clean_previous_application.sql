{{ config(materialized='view', schema='clean', alias='previous_application') }}

-- Source grain: one row per previous application per run.
-- Every source and lineage column is exposed unchanged; repeated rows under one
-- parent key are preserved exactly as supplied.
select *
from {{ source('stg', 'previous_application') }}
