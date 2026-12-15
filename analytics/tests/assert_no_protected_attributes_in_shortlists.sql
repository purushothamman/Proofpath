select
  column_name
from `{{ target.project }}.{{ ref('mart_verified_shortlists').schema }}.INFORMATION_SCHEMA.COLUMNS`
where table_name = '{{ ref('mart_verified_shortlists').identifier }}'
  and lower(column_name) in ('gender', 'social_category', 'email')
