select
  s.shortlist_row_id,
  s.tenant_id,
  job_id,
  j.tenant_id as evidence_tenant_id
from {{ ref('mart_verified_shortlists') }} s
cross join unnest(s.evidence_job_ids) as job_id
inner join {{ ref('int_job_terminal_state') }} j
  on j.job_id = job_id
where j.tenant_id != s.tenant_id
