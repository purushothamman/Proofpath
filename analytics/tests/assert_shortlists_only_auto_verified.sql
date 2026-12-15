select
  s.shortlist_row_id,
  s.tenant_id,
  job_id
from {{ ref('mart_verified_shortlists') }} s
cross join unnest(s.evidence_job_ids) as job_id
left join {{ ref('int_credentials_resolved') }} c
  on c.tenant_id = s.tenant_id
 and c.canonical_job_id = job_id
 and c.verification_level = 'AUTO_VERIFIED'
 and c.credential_type != 'RESUME'
where c.canonical_job_id is null
