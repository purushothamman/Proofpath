select
  snapshot_ts,
  tenant_id,
  slug,
  name,
  aishe_code,
  status
from {{ source('raw', 'tenant_snapshots') }}
qualify row_number() over (partition by tenant_id order by snapshot_ts desc) = 1
