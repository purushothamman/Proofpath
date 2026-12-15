select
  tenant_id,
  student_id,
  count(*) as jobs_terminal_total,
  countif(terminal_status = 'COMPLETED') as completed_jobs,
  countif(terminal_status = 'COMPLETED' and verification_level = 'AUTO_VERIFIED') as auto_verified_jobs,
  countif(terminal_status = 'COMPLETED' and verification_level = 'NEEDS_REVIEW') as needs_review_jobs,
  countif(terminal_status = 'COMPLETED' and verification_level = 'SELF_DECLARED') as self_declared_jobs,
  countif(terminal_status = 'DEAD_LETTER') as dead_letter_jobs,
  countif(terminal_status = 'DUPLICATE_SKIPPED') as duplicate_jobs,
  countif(terminal_status = 'DUPLICATE_SKIPPED' and is_cross_student_duplicate) as cross_student_duplicate_jobs,
  countif(
    terminal_status in ('COMPLETED', 'DEAD_LETTER')
    and coalesce(credential_type, document_type_hint, 'OTHER') != 'RESUME'
  ) as verification_denominator,
  countif(
    terminal_status = 'COMPLETED'
    and coalesce(credential_type, document_type_hint, 'OTHER') != 'RESUME'
    and verification_level = 'AUTO_VERIFIED'
  ) as verification_numerator
from {{ ref('int_job_terminal_state') }}
group by tenant_id, student_id
