{{
  config(
    materialized='incremental',
    unique_key='event_id',
    incremental_strategy='merge',
    partition_by={'field': 'event_date', 'data_type': 'date', 'granularity': 'day'},
    cluster_by=['tenant_id', 'terminal_status', 'job_id'],
    on_schema_change='append_new_columns'
  )
}}

with src as (
  select *
  from {{ source('raw', 'verification_events') }}
  {% if is_incremental() %}
  where ingested_at > (
    select timestamp_sub(
      max(ingested_at),
      interval {{ var('staging_incremental_lookback_hours') }} hour
    )
    from {{ this }}
  )
  {% endif %}
  qualify row_number() over (partition by event_id order by ingested_at) = 1
)

select
  event_id,
  event_type,
  event_schema_version,
  event_ts,
  date(event_ts) as event_date,
  ingested_at,
  tenant_id,
  job_id,
  student_id,
  terminal_status,
  canonical_job_id,
  is_cross_student_duplicate,
  sha256,
  mime_type,
  file_size_bytes,
  page_count,
  document_type_hint,
  attempt_count,
  replay_count,
  submitted_at,
  processing_started_at,
  processing_duration_ms,
  error_code,
  error_retryable,
  extraction_method,
  llm_model,
  prompt_version,
  llm_input_tokens,
  llm_output_tokens,
  verification_level,
  extraction_schema_version,
  json_value(extracted_data, '$.credential_type')                              as credential_type,
  json_value(extracted_data, '$.title')                                        as credential_title,
  json_value(extracted_data, '$.holder_name_match')                            as holder_name_match,
  json_value(extracted_data, '$.issuer_name')                                  as issuer_name,
  json_value(extracted_data, '$.issuer_name_normalized')                       as issuer_name_normalized,
  safe_cast(json_value(extracted_data, '$.issue_date')  as date)               as issue_date,
  safe_cast(json_value(extracted_data, '$.start_date')  as date)               as start_date,
  safe_cast(json_value(extracted_data, '$.end_date')    as date)               as end_date,
  safe_cast(json_value(extracted_data, '$.expiry_date') as date)               as expiry_date,
  safe_cast(json_value(extracted_data, '$.overall_confidence') as float64)     as overall_confidence,
  array(select json_value(w) from unnest(json_query_array(extracted_data, '$.warnings')) w) as warnings,
  array(
    select as struct
      json_value(s, '$.name')                             as name,
      json_value(s, '$.name_normalized')                  as name_normalized,
      safe_cast(json_value(s, '$.confidence') as float64) as confidence
    from unnest(json_query_array(extracted_data, '$.skills')) s
  ) as skills
from src
