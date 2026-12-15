{{ config(severity='warn') }}

select
  j.tenant_id,
  j.job_id,
  j.student_id
from {{ ref('int_job_terminal_state') }} j
left join {{ ref('int_students_enriched') }} e
  on e.tenant_id = j.tenant_id
 and e.student_id = j.student_id
where e.student_id is null
