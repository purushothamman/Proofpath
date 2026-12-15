with auto_skills as (
  select
    s.tenant_id,
    s.student_id,
    s.canonical_skill,
    any_value(s.skill_category) as skill_category,
    count(distinct s.credential_entity_key) as evidence_count,
    array_agg(distinct s.canonical_job_id order by s.canonical_job_id) as evidence_job_ids,
    array_agg(distinct s.credential_type order by s.credential_type) as evidence_credential_types,
    max(s.confidence) as max_skill_confidence,
    max(coalesce(s.issue_date, s.end_date)) as latest_evidence_date
  from {{ ref('int_credential_skills') }} s
  where s.verification_level = 'AUTO_VERIFIED'
    and s.credential_type != 'RESUME'
  group by s.tenant_id, s.student_id, s.canonical_skill
),
student_totals as (
  select
    tenant_id,
    student_id,
    count(distinct canonical_skill) as student_verified_skill_count
  from auto_skills
  group by tenant_id, student_id
),
student_creds as (
  select
    tenant_id,
    student_id,
    count(distinct credential_entity_key) as student_verified_credential_count
  from {{ ref('int_credentials_resolved') }}
  where verification_level = 'AUTO_VERIFIED'
    and credential_type != 'RESUME'
  group by tenant_id, student_id
)

select
  to_hex(md5(concat(e.tenant_id, '|', e.student_id, '|', a.canonical_skill))) as shortlist_row_id,
  e.tenant_id,
  e.student_id,
  e.roll_number,
  e.full_name,
  e.department,
  e.program,
  e.graduation_year,
  e.cohort_code,
  a.canonical_skill,
  a.skill_category,
  a.evidence_count,
  a.evidence_job_ids,
  a.evidence_credential_types,
  a.max_skill_confidence,
  a.latest_evidence_date,
  coalesce(st.student_verified_skill_count, 0) as student_verified_skill_count,
  coalesce(sc.student_verified_credential_count, 0) as student_verified_credential_count,
  coalesce(st.student_verified_skill_count, 0) >= {{ var('shortlist_min_verified_skills') }} as shortlist_eligible,
  current_timestamp() as refreshed_at
from {{ ref('int_students_enriched') }} e
inner join auto_skills a
  on a.tenant_id = e.tenant_id
 and a.student_id = e.student_id
left join student_totals st
  on st.tenant_id = e.tenant_id
 and st.student_id = e.student_id
left join student_creds sc
  on sc.tenant_id = e.tenant_id
 and sc.student_id = e.student_id
where e.is_active
