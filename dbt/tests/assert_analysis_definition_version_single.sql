-- Version rule: one reviewed definition version per run, equal to the supplied value.
select
    load_run_id,
    count(distinct analysis_definition_version) as version_count,
    min(analysis_definition_version) as observed_version
from {{ ref('fact_application_risk') }}
where load_run_id = {{ load_run_id() }}
group by load_run_id
having count(distinct analysis_definition_version) <> 1
    or min(analysis_definition_version) <> '{{ analysis_definition_version() }}'
