with completed as (
  select
    *,
    to_hex(
      sha256(
        concat(
          tenant_id, '|',
          student_id, '|',
          credential_type, '|',
          coalesce(issuer_name_normalized, ''), '|',
          {{ normalize_skill('credential_title') }}, '|',
          coalesce(cast(coalesce(issue_date, end_date) as string), '')
        )
      )
    ) as credential_entity_key,
    case verification_level
      when 'AUTO_VERIFIED' then 1
      when 'NEEDS_REVIEW' then 2
      else 3
    end as level_rank
  from {{ ref('int_job_terminal_state') }}
  where terminal_status = 'COMPLETED'
),
agg as (
  select
    tenant_id,
    credential_entity_key,
    array_agg(job_id order by job_id) as resolved_job_ids,
    count(*) as member_count
  from completed
  group by tenant_id, credential_entity_key
),
canonical as (
  select *
  from completed
  qualify row_number() over (
    partition by tenant_id, credential_entity_key
    order by level_rank asc, event_ts asc, job_id asc
  ) = 1
)

select
  c.tenant_id,
  c.credential_entity_key,
  c.job_id as canonical_job_id,
  c.student_id,
  c.credential_type,
  c.credential_title,
  c.holder_name_match,
  c.issuer_name,
  c.issuer_name_normalized,
  c.issue_date,
  c.start_date,
  c.end_date,
  c.expiry_date,
  c.overall_confidence,
  c.verification_level,
  c.warnings,
  c.skills,
  c.event_ts,
  a.resolved_job_ids,
  a.member_count,
  {{ academic_year("coalesce(c.issue_date, c.end_date, date(c.event_ts, 'Asia/Kolkata'))") }} as credential_academic_year
from canonical c
inner join agg a
  on a.tenant_id = c.tenant_id
 and a.credential_entity_key = c.credential_entity_key
