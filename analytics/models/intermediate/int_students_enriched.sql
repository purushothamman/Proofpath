select
  p.tenant_id,
  p.student_id,
  p.roll_number,
  p.full_name,
  p.email,
  p.department,
  p.program,
  p.admission_year,
  p.graduation_year,
  p.cohort_code,
  concat(p.department, '-', cast(p.graduation_year as string)) as cohort_key,
  p.gender,
  p.social_category,
  p.gender_group,
  p.social_category_group,
  p.is_active,
  p.created_at,
  t.name as tenant_name,
  t.slug as tenant_slug,
  t.aishe_code,
  t.status as tenant_status
from {{ ref('stg_student_profiles') }} p
inner join {{ ref('stg_tenants') }} t
  on t.tenant_id = p.tenant_id
