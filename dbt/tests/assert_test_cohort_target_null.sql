-- DQ-07: the test cohort has no observed outcome; target must stay NULL.
select load_run_id, sk_id_curr
from {{ ref('clean_application') }}
where load_run_id = {{ load_run_id() }}
  and cohort = 'test'
  and target is not null
