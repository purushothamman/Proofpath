select *
from {{ ref('stg_verification_events') }}
qualify row_number() over (
  partition by tenant_id, job_id
  order by replay_count desc, event_ts desc, ingested_at desc
) = 1
