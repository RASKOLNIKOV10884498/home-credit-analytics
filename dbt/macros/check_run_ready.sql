{% macro check_run_ready() -%}
    {#- Read-only precondition. It never writes audit history and never changes run
        state; it raises so the build stops before any model is created. -#}
    {%- set run_id = load_run_id() -%}
DO $hca$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM {{ source('audit', 'load_run') }} r
        WHERE r.load_run_id = {{ run_id }}
          AND r.load_status = 'validated'
          AND r.active_for_reporting = false
    ) THEN
        RAISE EXCEPTION 'RUN_NOT_READY: load_run_id % is not a validated, inactive run', {{ run_id }};
    END IF;

    IF (SELECT count(*)
        FROM {{ source('audit', 'source_file') }} f
        WHERE f.load_run_id = {{ run_id }}
          AND f.validation_state = 'loaded') <> 4 THEN
        RAISE EXCEPTION 'RUN_NOT_READY: load_run_id % does not have four loaded source files', {{ run_id }};
    END IF;

    IF EXISTS (
        SELECT 1
        FROM {{ source('audit', 'admission') }} a
        WHERE a.load_run_id = {{ run_id }}
          AND a.status IN ('open', 'uncertain')
    ) THEN
        RAISE EXCEPTION 'RUN_NOT_READY: load_run_id % has an open or uncertain admission', {{ run_id }};
    END IF;
END
$hca$;
{%- endmacro %}
