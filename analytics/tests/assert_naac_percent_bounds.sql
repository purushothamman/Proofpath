select
  summary_row_id,
  metric_value
from {{ ref('mart_naac_nirf_summary') }}
where unit = 'PERCENT'
  and not is_suppressed
  and (metric_value is null or metric_value < 0 or metric_value > 100)
