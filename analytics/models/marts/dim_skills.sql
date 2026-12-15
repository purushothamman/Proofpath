with aliases_agg as (
  select
    canonical_skill,
    array_agg(alias order by alias) as aliases
  from {{ ref('skill_aliases') }}
  group by canonical_skill
)

select
  t.canonical_skill,
  t.skill_category,
  t.is_technical,
  coalesce(a.aliases, []) as aliases,
  coalesce(d.demand_weight, 0.0) as demand_weight,
  current_timestamp() as refreshed_at
from {{ ref('skill_taxonomy') }} t
left join aliases_agg a
  on a.canonical_skill = t.canonical_skill
left join {{ ref('skill_demand') }} d
  on d.canonical_skill = t.canonical_skill
