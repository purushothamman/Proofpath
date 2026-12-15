select
  fairness_row_id
from {{ ref('mart_fairness_audit') }}
where is_suppressed
  and (
    rate is not null
    or numerator is not null
    or denominator is not null
    or disparate_impact_ratio is not null
  )
