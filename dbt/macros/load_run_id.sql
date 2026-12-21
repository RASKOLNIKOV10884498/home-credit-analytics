{% macro load_run_id() -%}
    {#- The run is always explicit. `var('load_run_id')` has no default, so a
        missing value fails compilation; a non-integer value fails validation. -#}
    {%- set raw = var('load_run_id') -%}
    {%- set text = raw | string -%}
    {%- if not modules.re.fullmatch('[0-9]+', text) -%}
        {{ exceptions.raise_compiler_error(
            "load_run_id must be a positive integer; got '" ~ text ~ "'."
        ) }}
    {%- endif -%}
    {{ return(text | int) }}
{%- endmacro %}
