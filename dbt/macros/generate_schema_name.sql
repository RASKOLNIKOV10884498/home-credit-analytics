{% macro generate_schema_name(custom_schema_name, node) -%}
    {#- dbt writes only to the exact schemas `clean` and `mart`.
        Any other resolution is a compiler error, never a `<target>_<schema>` fallback.

        Test nodes are the one exception, and it is inert: dbt names every test
        `dbt_test__audit` and, with `store_failures` pinned false, never creates a
        relation for it. Allowing the name lets `dbt parse` and `dbt build` compile
        without widening the analytical write surface. If failure storage were ever
        enabled, the build would fail on the missing database-level CREATE privilege
        rather than silently writing into `clean` or `mart`. -#}
    {%- set is_test = node.resource_type == 'test' -%}
    {%- set schema_name = custom_schema_name if custom_schema_name is not none else target.schema -%}
    {%- if is_test and schema_name == 'dbt_test__audit' -%}
        {{ schema_name }}
    {%- elif schema_name not in ['clean', 'mart'] -%}
        {{ exceptions.raise_compiler_error(
            "Node '" ~ node.name ~ "' resolves to schema '" ~ schema_name
            ~ "'; only 'clean' and 'mart' are permitted."
        ) }}
    {%- else -%}
        {{ schema_name }}
    {%- endif -%}
{%- endmacro %}
