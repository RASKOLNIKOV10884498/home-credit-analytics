-- depends_on: {{ ref('clean_application') }}
-- The six amt_req_credit_bureau_* fields count inquiries and are integers.
-- Require every monetary column even if the upstream view dropped or renamed it.
with expected(column_name) as (
    values ('amt_credit'), ('amt_annuity'), ('amt_income_total'), ('amt_goods_price')
)
select e.column_name, c.data_type
from expected e
left join information_schema.columns c
    on c.table_schema = 'clean' and c.table_name = 'application'
    and c.column_name = e.column_name
where c.data_type is distinct from 'numeric'
