{% macro analysis_definition_version() -%}
    {#- One reviewed definition version per build. The canonical value lives in
        dbt/analysis_definition_version.txt; the invocation reads that file and passes
        it as --vars. dbt's Jinja sandbox has no file I/O, so the macro enforces
        presence and format rather than reading the file itself. -#}
    {%- set raw = var('analysis_definition_version', none) -%}
    {%- if raw is none -%}
        {{ exceptions.raise_compiler_error(
            "analysis_definition_version is required. Pass --vars \"{load_run_id: <id>, "
            ~ "analysis_definition_version: $(cat dbt/analysis_definition_version.txt)}\"."
        ) }}
    {%- endif -%}
    {%- set text = raw | string -%}
    {%- if not modules.re.fullmatch('[0-9]{4}-[0-9]{2}-[0-9]{2}[.][0-9]+', text) -%}
        {{ exceptions.raise_compiler_error(
            "analysis_definition_version must match YYYY-MM-DD.N; got '" ~ text ~ "'."
        ) }}
    {%- endif -%}
    {{ return(text) }}
{%- endmacro %}
