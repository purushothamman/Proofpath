with student_eligibility as (
  select distinct
    tenant_id,
    student_id,
    shortlist_eligible
  from {{ ref('mart_verified_shortlists') }}
  where shortlist_eligible
),
base_students as (
  select
    e.tenant_id,
    e.student_id,
    e.graduation_year,
    e.department,
    e.gender_group,
    e.social_category_group,
    coalesce(st.verification_numerator, 0) as verification_numerator,
    coalesce(st.verification_denominator, 0) as verification_denominator,
    if(se.student_id is not null, 1, 0) as is_shortlist_eligible
  from {{ ref('int_students_enriched') }} e
  left join {{ ref('int_student_submission_stats') }} st
    on st.tenant_id = e.tenant_id
   and st.student_id = e.student_id
  left join student_eligibility se
    on se.tenant_id = e.tenant_id
   and se.student_id = e.student_id
  where e.is_active
),
dim_rows as (
  select tenant_id, graduation_year, 'GENDER' as audit_dimension, gender_group as group_value,
         student_id, verification_numerator, verification_denominator, is_shortlist_eligible
  from base_students
  union all
  select tenant_id, graduation_year, 'SOCIAL_CATEGORY' as audit_dimension, social_category_group as group_value,
         student_id, verification_numerator, verification_denominator, is_shortlist_eligible
  from base_students
  union all
  select tenant_id, graduation_year, 'DEPARTMENT' as audit_dimension, department as group_value,
         student_id, verification_numerator, verification_denominator, is_shortlist_eligible
  from base_students
),
grouped_metrics as (
  select
    tenant_id,
    graduation_year,
    audit_dimension,
    'VERIFICATION_SUCCESS_RATE' as metric_name,
    group_value,
    count(distinct student_id) as group_student_count,
    sum(verification_numerator) as raw_numerator,
    sum(verification_denominator) as raw_denominator
  from dim_rows
  group by tenant_id, graduation_year, audit_dimension, group_value

  union all

  select
    tenant_id,
    graduation_year,
    audit_dimension,
    'SHORTLIST_ELIGIBILITY_RATE' as metric_name,
    group_value,
    count(distinct student_id) as group_student_count,
    sum(is_shortlist_eligible) as raw_numerator,
    count(distinct student_id) as raw_denominator
  from dim_rows
  group by tenant_id, graduation_year, audit_dimension, group_value
),
with_suppression as (
  select
    *,
    (group_student_count < {{ var('fairness_min_group_size') }} or raw_denominator = 0) as is_suppressed,
    if(
      group_student_count < {{ var('fairness_min_group_size') }} or raw_denominator = 0,
      cast(null as int64),
      raw_numerator
    ) as numerator,
    if(
      group_student_count < {{ var('fairness_min_group_size') }} or raw_denominator = 0,
      cast(null as int64),
      raw_denominator
    ) as denominator,
    if(
      group_student_count < {{ var('fairness_min_group_size') }} or raw_denominator = 0,
      cast(null as float64),
      safe_divide(cast(raw_numerator as float64), cast(raw_denominator as float64))
    ) as rate
  from grouped_metrics
),
ref_groups as (
  select
    tenant_id,
    graduation_year,
    audit_dimension,
    metric_name,
    group_value as reference_group_value,
    rate as reference_rate
  from with_suppression
  where not is_suppressed
    and group_value != 'UNDISCLOSED'
  qualify row_number() over (
    partition by tenant_id, graduation_year, audit_dimension, metric_name
    order by rate desc, group_student_count desc, group_value asc
  ) = 1
),
final_calc as (
  select
    w.tenant_id,
    w.graduation_year,
    w.audit_dimension,
    w.metric_name,
    w.group_value,
    w.group_student_count,
    w.numerator,
    w.denominator,
    w.rate,
    r.reference_group_value,
    r.reference_rate,
    if(
      w.is_suppressed or r.reference_rate is null or r.reference_rate = 0,
      cast(null as float64),
      least(1.0, safe_divide(w.rate, r.reference_rate))
    ) as disparate_impact_ratio,
    w.is_suppressed
  from with_suppression w
  left join ref_groups r
    on r.tenant_id = w.tenant_id
   and r.graduation_year = w.graduation_year
   and r.audit_dimension = w.audit_dimension
   and r.metric_name = w.metric_name
)

select
  to_hex(md5(concat(tenant_id, '|', cast(graduation_year as string), '|', audit_dimension, '|', metric_name, '|', group_value))) as fairness_row_id,
  tenant_id,
  graduation_year,
  audit_dimension,
  metric_name,
  group_value,
  group_student_count,
  numerator,
  denominator,
  rate,
  reference_group_value,
  reference_rate,
  disparate_impact_ratio,
  case
    when is_suppressed or disparate_impact_ratio is null then 'INSUFFICIENT_DATA'
    when disparate_impact_ratio < {{ var('fairness_dir_threshold') }} then 'REVIEW'
    else 'OK'
  end as parity_flag,
  is_suppressed,
  cast({{ var('fairness_min_group_size') }} as int64) as min_group_size,
  current_timestamp() as refreshed_at
from final_calc
