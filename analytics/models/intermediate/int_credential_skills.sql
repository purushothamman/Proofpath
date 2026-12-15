with unnested as (
  select
    c.tenant_id,
    c.credential_entity_key,
    c.student_id,
    c.canonical_job_id,
    c.credential_type,
    c.verification_level,
    c.issue_date,
    c.end_date,
    {{ normalize_skill('s.name_normalized') }} as raw_normalized,
    s.confidence
  from {{ ref('int_credentials_resolved') }} c
  cross join unnest(c.skills) as s
),
mapped as (
  select
    u.tenant_id,
    u.credential_entity_key,
    u.student_id,
    u.canonical_job_id,
    u.credential_type,
    u.verification_level,
    u.issue_date,
    u.end_date,
    coalesce(a.canonical_skill, u.raw_normalized) as canonical_skill,
    coalesce(t.skill_category, 'UNCATEGORIZED') as skill_category,
    t.canonical_skill is not null as is_taxonomy_match,
    u.confidence
  from unnested u
  left join {{ ref('skill_aliases') }} a
    on a.alias = u.raw_normalized
  left join {{ ref('skill_taxonomy') }} t
    on t.canonical_skill = coalesce(a.canonical_skill, u.raw_normalized)
  where u.raw_normalized != ''
)

select
  tenant_id,
  credential_entity_key,
  any_value(student_id) as student_id,
  any_value(canonical_job_id) as canonical_job_id,
  any_value(credential_type) as credential_type,
  any_value(verification_level) as verification_level,
  any_value(issue_date) as issue_date,
  any_value(end_date) as end_date,
  canonical_skill,
  any_value(skill_category) as skill_category,
  logical_or(is_taxonomy_match) as is_taxonomy_match,
  max(confidence) as confidence
from mapped
group by tenant_id, credential_entity_key, canonical_skill
