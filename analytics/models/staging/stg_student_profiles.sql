select
  snapshot_ts,
  tenant_id,
  student_id,
  roll_number,
  full_name,
  email,
  department,
  program,
  admission_year,
  graduation_year,
  cohort_code,
  gender,
  social_category,
  coalesce(gender, 'UNDISCLOSED') as gender_group,
  coalesce(social_category, 'UNDISCLOSED') as social_category_group,
  is_active,
  created_at
from {{ source('raw', 'student_profile_snapshots') }}
where snapshot_date >= date_sub(current_date('UTC'), interval {{ var('profile_snapshot_lookback_days') }} day)
qualify row_number() over (partition by tenant_id, student_id order by snapshot_ts desc) = 1
