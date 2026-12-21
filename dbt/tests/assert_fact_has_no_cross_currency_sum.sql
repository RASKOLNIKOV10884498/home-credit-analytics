-- depends_on: {{ ref('fact_application_risk') }}
-- Currency rule: the application-grain fact exposes counts only. Any money, sum or
-- currency column here would risk a cross-currency total, so its presence fails.
select table_schema, table_name, column_name
from information_schema.columns c
where table_schema = 'mart'
  and table_name = 'fact_application_risk'
  and (
      left(column_name, 4) = 'amt_'
      or right(column_name, 4) = '_sum'
      or column_name like '%debt%'
      or column_name like '%currency%'
  )
