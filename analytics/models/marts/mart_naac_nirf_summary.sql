with years as (
  select distinct tenant_id, credential_academic_year as academic_year
  from {{ ref('int_credentials_resolved') }}
  union distinct
  select
    tenant_id,
    {{ academic_year("current_date('Asia/Kolkata')") }} as academic_year
  from {{ ref('stg_tenants') }}
),
depts as (
  select distinct tenant_id, department
  from {{ ref('int_students_enriched') }}
  where is_active
  union distinct
  select tenant_id, 'ALL' as department
  from {{ ref('stg_tenants') }}
),
spine as (
  select
    y.tenant_id,
    t.name as tenant_name,
    t.aishe_code,
    y.academic_year,
    cast(substr(y.academic_year, 1, 4) as int64) as start_year,
    d.department
  from years y
  inner join {{ ref('stg_tenants') }} t
    on t.tenant_id = y.tenant_id
  inner join depts d
    on d.tenant_id = y.tenant_id
),
enrolled as (
  select
    s.tenant_id,
    s.academic_year,
    s.department,
    count(distinct e.student_id) as enrolled_count,
    count(distinct if(e.gender = 'FEMALE', e.student_id, null)) as female_enrolled_count
  from spine s
  left join {{ ref('int_students_enriched') }} e
    on e.tenant_id = s.tenant_id
   and e.is_active
   and (s.department = 'ALL' or e.department = s.department)
   and e.graduation_year > s.start_year
   and coalesce(e.admission_year, e.graduation_year - 4) <= s.start_year
  group by s.tenant_id, s.academic_year, s.department
),
cred_metrics as (
  select
    s.tenant_id,
    s.academic_year,
    s.department,
    count(distinct if(c.verification_level = 'AUTO_VERIFIED' and c.credential_type = 'INTERNSHIP_CERTIFICATE', c.student_id, null)) as students_internship,
    count(distinct if(c.verification_level = 'AUTO_VERIFIED' and c.credential_type = 'INTERNSHIP_CERTIFICATE', c.canonical_job_id, null)) as jobs_internship,
    count(distinct if(c.verification_level = 'AUTO_VERIFIED' and c.credential_type = 'COMPETITION_AWARD', c.credential_entity_key, null)) as count_awards,
    count(distinct if(c.verification_level = 'AUTO_VERIFIED' and c.credential_type = 'COMPETITION_AWARD', c.student_id, null)) as students_award,
    count(distinct if(c.verification_level = 'AUTO_VERIFIED' and c.credential_type = 'COMPETITION_AWARD', c.canonical_job_id, null)) as jobs_award,
    count(distinct if(c.verification_level = 'AUTO_VERIFIED' and c.credential_type = 'COURSE_CERTIFICATION', c.student_id, null)) as students_cert,
    count(distinct if(c.verification_level = 'AUTO_VERIFIED' and c.credential_type = 'COURSE_CERTIFICATION', c.canonical_job_id, null)) as jobs_cert,
    count(distinct if(c.verification_level = 'AUTO_VERIFIED' and c.credential_type != 'RESUME', c.credential_entity_key, null)) as total_verified_creds,
    count(distinct if(c.verification_level = 'AUTO_VERIFIED' and c.credential_type != 'RESUME', c.canonical_job_id, null)) as jobs_verified_total,
    count(distinct if(c.verification_level = 'NEEDS_REVIEW' and c.credential_type != 'RESUME', c.credential_entity_key, null)) as needs_review_creds,
    count(distinct if(c.verification_level = 'NEEDS_REVIEW' and c.credential_type != 'RESUME', c.canonical_job_id, null)) as jobs_needs_review
  from spine s
  left join {{ ref('int_credentials_resolved') }} c
    on c.tenant_id = s.tenant_id
   and c.credential_academic_year = s.academic_year
  left join {{ ref('int_students_enriched') }} e
    on e.tenant_id = c.tenant_id
   and e.student_id = c.student_id
   and (s.department = 'ALL' or e.department = s.department)
  where c.credential_entity_key is null or e.student_id is not null
  group by s.tenant_id, s.academic_year, s.department
),
dlq_metrics as (
  select
    s.tenant_id,
    s.academic_year,
    s.department,
    count(distinct j.job_id) as dead_letter_count
  from spine s
  left join {{ ref('int_job_terminal_state') }} j
    on j.tenant_id = s.tenant_id
   and j.terminal_status = 'DEAD_LETTER'
   and {{ academic_year("date(j.event_ts, 'Asia/Kolkata')") }} = s.academic_year
  left join {{ ref('int_students_enriched') }} e
    on e.tenant_id = j.tenant_id
   and e.student_id = j.student_id
   and (s.department = 'ALL' or e.department = s.department)
  where j.job_id is null or e.student_id is not null
  group by s.tenant_id, s.academic_year, s.department
),
unioned as (
  select s.tenant_id, s.tenant_name, s.aishe_code, s.academic_year, s.department,
         'ENROLLED_STUDENTS' as metric_code, 'Enrolled Students' as metric_label,
         'Context' as naac_reference, 'Context' as nirf_reference, 'COUNT' as unit,
         en.enrolled_count as numerator, cast(null as int64) as denominator,
         cast(en.enrolled_count as numeric) as metric_value, false as is_suppressed, 0 as evidence_job_count
  from spine s
  inner join enrolled en using (tenant_id, academic_year, department)

  union all
  select s.tenant_id, s.tenant_name, s.aishe_code, s.academic_year, s.department,
         'STUDENTS_WITH_VERIFIED_INTERNSHIP', 'Students with Verified Internship',
         'Criterion 1 — Curricular Aspects: internships / field projects', cast(null as string), 'COUNT',
         cm.students_internship, cast(null as int64), cast(cm.students_internship as numeric), false, cm.jobs_internship
  from spine s inner join cred_metrics cm using (tenant_id, academic_year, department)

  union all
  select s.tenant_id, s.tenant_name, s.aishe_code, s.academic_year, s.department,
         'PCT_STUDENTS_WITH_VERIFIED_INTERNSHIP', 'Percentage of Students with Verified Internship',
         'Criterion 1 — internships / field projects', cast(null as string), 'PERCENT',
         cm.students_internship, en.enrolled_count,
         cast(round(safe_divide(cm.students_internship * 100.0, nullif(en.enrolled_count, 0)), 2) as numeric),
         en.enrolled_count = 0, cm.jobs_internship
  from spine s
  inner join enrolled en using (tenant_id, academic_year, department)
  inner join cred_metrics cm using (tenant_id, academic_year, department)

  union all
  select s.tenant_id, s.tenant_name, s.aishe_code, s.academic_year, s.department,
         'VERIFIED_COMPETITION_AWARDS', 'Verified Competition Awards',
         'Criterion 5 — Student Support & Progression: awards / medals', cast(null as string), 'COUNT',
         cm.count_awards, cast(null as int64), cast(cm.count_awards as numeric), false, cm.jobs_award
  from spine s inner join cred_metrics cm using (tenant_id, academic_year, department)

  union all
  select s.tenant_id, s.tenant_name, s.aishe_code, s.academic_year, s.department,
         'STUDENTS_WITH_VERIFIED_AWARD', 'Students with Verified Award',
         'Criterion 5 — awards / medals', cast(null as string), 'COUNT',
         cm.students_award, cast(null as int64), cast(cm.students_award as numeric), false, cm.jobs_award
  from spine s inner join cred_metrics cm using (tenant_id, academic_year, department)

  union all
  select s.tenant_id, s.tenant_name, s.aishe_code, s.academic_year, s.department,
         'STUDENTS_WITH_VERIFIED_CERTIFICATION', 'Students with Verified Course Certification',
         'Criteria 1/5 — value-added & capability-enhancement courses', cast(null as string), 'COUNT',
         cm.students_cert, cast(null as int64), cast(cm.students_cert as numeric), false, cm.jobs_cert
  from spine s inner join cred_metrics cm using (tenant_id, academic_year, department)

  union all
  select s.tenant_id, s.tenant_name, s.aishe_code, s.academic_year, s.department,
         'PCT_STUDENTS_WITH_VERIFIED_CERTIFICATION', 'Percentage of Students with Verified Certification',
         'Criteria 1/5', cast(null as string), 'PERCENT',
         cm.students_cert, en.enrolled_count,
         cast(round(safe_divide(cm.students_cert * 100.0, nullif(en.enrolled_count, 0)), 2) as numeric),
         en.enrolled_count = 0, cm.jobs_cert
  from spine s
  inner join enrolled en using (tenant_id, academic_year, department)
  inner join cred_metrics cm using (tenant_id, academic_year, department)

  union all
  select s.tenant_id, s.tenant_name, s.aishe_code, s.academic_year, s.department,
         'VERIFIED_CREDENTIALS_TOTAL', 'Total Verified Credentials',
         'Supporting evidence', cast(null as string), 'COUNT',
         cm.total_verified_creds, cast(null as int64), cast(cm.total_verified_creds as numeric), false, cm.jobs_verified_total
  from spine s inner join cred_metrics cm using (tenant_id, academic_year, department)

  union all
  select s.tenant_id, s.tenant_name, s.aishe_code, s.academic_year, s.department,
         'PCT_FEMALE_ENROLLED', 'Percentage Female Enrolled',
         cast(null as string), 'OI — Outreach & Inclusivity: women diversity', 'PERCENT',
         if(en.enrolled_count < {{ var('fairness_min_group_size') }}, cast(null as int64), en.female_enrolled_count),
         if(en.enrolled_count < {{ var('fairness_min_group_size') }}, cast(null as int64), en.enrolled_count),
         if(en.enrolled_count < {{ var('fairness_min_group_size') }}, cast(null as numeric),
            cast(round(safe_divide(en.female_enrolled_count * 100.0, nullif(en.enrolled_count, 0)), 2) as numeric)),
         en.enrolled_count < {{ var('fairness_min_group_size') }}, 0
  from spine s inner join enrolled en using (tenant_id, academic_year, department)

  union all
  select s.tenant_id, s.tenant_name, s.aishe_code, s.academic_year, s.department,
         'NEEDS_REVIEW_CREDENTIALS', 'Credentials Needing Review',
         'Internal data quality', cast(null as string), 'COUNT',
         cm.needs_review_creds, cast(null as int64), cast(cm.needs_review_creds as numeric), false, cm.jobs_needs_review
  from spine s inner join cred_metrics cm using (tenant_id, academic_year, department)

  union all
  select s.tenant_id, s.tenant_name, s.aishe_code, s.academic_year, s.department,
         'DEAD_LETTER_SUBMISSIONS', 'Dead-Letter Submissions',
         'Internal data quality', cast(null as string), 'COUNT',
         dm.dead_letter_count, cast(null as int64), cast(dm.dead_letter_count as numeric), false, dm.dead_letter_count
  from spine s inner join dlq_metrics dm using (tenant_id, academic_year, department)
)

select
  to_hex(md5(concat(tenant_id, '|', academic_year, '|', department, '|', metric_code))) as summary_row_id,
  tenant_id,
  tenant_name,
  aishe_code,
  academic_year,
  department,
  metric_code,
  metric_label,
  naac_reference,
  nirf_reference,
  unit,
  numerator,
  denominator,
  metric_value,
  is_suppressed,
  evidence_job_count,
  current_timestamp() as refreshed_at
from unioned
