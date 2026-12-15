select
  shortlist_row_id,
  cred_type
from {{ ref('mart_verified_shortlists') }}
cross join unnest(evidence_credential_types) as cred_type
where cred_type = 'RESUME'
