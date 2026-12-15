with cohorts as (
  select
    tenant_id,
    graduation_year,
    department,
    count(distinct student_id) as cohort_size
  from {{ ref('int_students_enriched') }}
  where is_active
  group by tenant_id, graduation_year, department
),
verified_skill_students as (
  select
    e.tenant_id,
    e.graduation_year,
    e.department,
    s.canonical_skill,
    any_value(s.skill_category) as skill_category,
    count(distinct e.student_id) as students_with_skill
  from {{ ref('int_students_enriched') }} e
  inner join {{ ref('int_credential_skills') }} s
    on s.tenant_id = e.tenant_id
   and s.student_id = e.student_id
  where e.is_active
    and s.verification_level = 'AUTO_VERIFIED'
    and s.credential_type != 'RESUME'
  group by e.tenant_id, e.graduation_year, e.department, s.canonical_skill
),
demanded_skills as (
  select
    canonical_skill,
    skill_category,
    demand_weight
  from {{ ref('dim_skills') }}
  where demand_weight > 0
),
cohort_skill_universe as (
  select
    c.tenant_id,
    c.graduation_year,
    c.department,
    c.cohort_size,
    d.canonical_skill,
    d.skill_category,
    d.demand_weight
  from cohorts c
  cross join demanded_skills d

  union distinct

  select
    c.tenant_id,
    c.graduation_year,
    c.department,
    c.cohort_size,
    v.canonical_skill,
    v.skill_category,
    coalesce(ds.demand_weight, 0.0) as demand_weight
  from cohorts c
  inner join verified_skill_students v
    on v.tenant_id = c.tenant_id
   and v.graduation_year = c.graduation_year
   and v.department = c.department
  left join {{ ref('dim_skills') }} ds
    on ds.canonical_skill = v.canonical_skill
),
scored as (
  select
    u.tenant_id,
    u.graduation_year,
    u.department,
    u.canonical_skill,
    u.skill_category,
    u.cohort_size,
    coalesce(v.students_with_skill, 0) as students_with_skill,
    safe_divide(cast(coalesce(v.students_with_skill, 0) as float64), cast(u.cohort_size as float64)) as coverage_ratio,
    u.demand_weight,
    u.demand_weight * (
      1.0 - safe_divide(cast(coalesce(v.students_with_skill, 0) as float64), cast(u.cohort_size as float64))
    ) as gap_score
  from cohort_skill_universe u
  left join verified_skill_students v
    on v.tenant_id = u.tenant_id
   and v.graduation_year = u.graduation_year
   and v.department = u.department
   and v.canonical_skill = u.canonical_skill
)

select
  to_hex(md5(concat(tenant_id, '|', cast(graduation_year as string), '|', department, '|', canonical_skill))) as heatmap_cell_id,
  tenant_id,
  graduation_year,
  department,
  canonical_skill,
  skill_category,
  cohort_size,
  students_with_skill,
  coverage_ratio,
  demand_weight,
  gap_score,
  case
    when demand_weight = 0 then 'NOT_DEMANDED'
    when gap_score >= {{ var('gap_band_critical') }} then 'CRITICAL'
    when gap_score >= {{ var('gap_band_high') }} then 'HIGH'
    when gap_score >= {{ var('gap_band_moderate') }} then 'MODERATE'
    else 'LOW'
  end as gap_band,
  current_timestamp() as refreshed_at
from scored
