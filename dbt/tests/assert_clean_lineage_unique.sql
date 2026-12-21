-- DQ-06: every clean row traces to exactly one original logical source row per file.
--
-- The lineage key is (source_file_id, source_row_number) — NOT source_row_number alone, and
-- not (load_run_id, source_row_number). application_train.csv and application_test.csv share
-- stg.application and each restarts row numbering at 1, so the row ordinal is only unique
-- within a file: 356,255 rows carry just 307,511 distinct row numbers. Omitting source_file_id
-- would report a false duplicate violation on every application row number <= 48,744.
-- Recorded by the 2026-11-12 data readiness audit (finding D-02).
with checks as (
    select
        'application' as relation_name,
        count(*) as row_count,
        count(distinct source_file_id::text || ':' || source_row_number::text) as distinct_lineage
    from {{ ref('clean_application') }}
    where load_run_id = {{ load_run_id() }}
    union all
    select
        'previous_application',
        count(*),
        count(distinct source_file_id::text || ':' || source_row_number::text)
    from {{ ref('clean_previous_application') }}
    where load_run_id = {{ load_run_id() }}
    union all
    select
        'bureau',
        count(*),
        count(distinct source_file_id::text || ':' || source_row_number::text)
    from {{ ref('clean_bureau') }}
    where load_run_id = {{ load_run_id() }}
)

select * from checks where row_count <> distinct_lineage
