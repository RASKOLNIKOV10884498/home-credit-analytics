-- DQ-07: train and test application identifiers must be disjoint within the run.
select sk_id_curr
from {{ ref('clean_application') }}
where load_run_id = {{ load_run_id() }} and cohort = 'train'
intersect
select sk_id_curr
from {{ ref('clean_application') }}
where load_run_id = {{ load_run_id() }} and cohort = 'test'
