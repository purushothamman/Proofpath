locals {
  datasets = toset(["raw", "seeds", "staging", "intermediate", "marts"])
}

resource "google_bigquery_dataset" "datasets" {
  for_each   = local.datasets
  project    = var.project_id
  dataset_id = each.value
  location   = var.region
}

resource "google_bigquery_table" "verification_events" {
  project             = var.project_id
  dataset_id          = google_bigquery_dataset.datasets["raw"].dataset_id
  table_id            = "verification_events"
  deletion_protection = false

  time_partitioning {
    type  = "DAY"
    field = "event_ts"
  }

  clustering = ["tenant_id", "terminal_status", "student_id"]

  schema = jsonencode([
    { name = "event_id", type = "STRING", mode = "REQUIRED" },
    { name = "event_ts", type = "TIMESTAMP", mode = "REQUIRED" },
    { name = "job_id", type = "STRING", mode = "REQUIRED" },
    { name = "tenant_id", type = "STRING", mode = "REQUIRED" },
    { name = "student_id", type = "STRING", mode = "REQUIRED" },
    { name = "sha256", type = "STRING", mode = "REQUIRED" },
    { name = "document_type", type = "STRING", mode = "NULLABLE" },
    { name = "extraction_source", type = "STRING", mode = "NULLABLE" },
    { name = "terminal_status", type = "STRING", mode = "REQUIRED" },
    { name = "credential_status", type = "STRING", mode = "NULLABLE" },
    { name = "is_duplicate", type = "BOOL", mode = "REQUIRED" },
    { name = "canonical_job_id", type = "STRING", mode = "NULLABLE" },
    { name = "is_replay", type = "BOOL", mode = "REQUIRED" },
    { name = "replay_reason", type = "STRING", mode = "NULLABLE" },
    { name = "error_code", type = "STRING", mode = "NULLABLE" },
    { name = "error_retryable", type = "BOOL", mode = "NULLABLE" },
    { name = "processing_ms", type = "INT64", mode = "NULLABLE" },
    { name = "delivery_attempt", type = "INT64", mode = "REQUIRED" },
    { name = "extractor_model", type = "STRING", mode = "NULLABLE" },
    { name = "extracted_data", type = "JSON", mode = "NULLABLE" },
    { name = "ingested_at", type = "TIMESTAMP", mode = "REQUIRED" },
  ])
}

resource "google_bigquery_table" "student_profile_snapshots" {
  project             = var.project_id
  dataset_id          = google_bigquery_dataset.datasets["raw"].dataset_id
  table_id            = "student_profile_snapshots"
  deletion_protection = false

  time_partitioning {
    type          = "DAY"
    field         = "snapshot_date"
    expiration_ms = 34560000000 # 400 days
  }

  clustering = ["tenant_id", "student_id"]

  schema = jsonencode([
    { name = "snapshot_date", type = "DATE", mode = "REQUIRED" },
    { name = "tenant_id", type = "STRING", mode = "REQUIRED" },
    { name = "student_id", type = "STRING", mode = "REQUIRED" },
    { name = "department", type = "STRING", mode = "NULLABLE" },
    { name = "graduation_year", type = "INT64", mode = "NULLABLE" },
    { name = "gender", type = "STRING", mode = "NULLABLE" },
    { name = "social_category", type = "STRING", mode = "NULLABLE" },
    { name = "is_active", type = "BOOL", mode = "REQUIRED" },
    { name = "exported_at", type = "TIMESTAMP", mode = "REQUIRED" },
  ])
}

resource "google_bigquery_table" "tenant_snapshots" {
  project             = var.project_id
  dataset_id          = google_bigquery_dataset.datasets["raw"].dataset_id
  table_id            = "tenant_snapshots"
  deletion_protection = false

  schema = jsonencode([
    { name = "snapshot_ts", type = "TIMESTAMP", mode = "REQUIRED" },
    { name = "tenant_id", type = "STRING", mode = "REQUIRED" },
    { name = "slug", type = "STRING", mode = "REQUIRED" },
    { name = "name", type = "STRING", mode = "REQUIRED" },
    { name = "tier", type = "STRING", mode = "REQUIRED" },
    { name = "is_active", type = "BOOL", mode = "REQUIRED" },
  ])
}

# Dataset IAM bindings (§6.2)
resource "google_bigquery_dataset_iam_member" "raw_worker_editor" {
  project    = var.project_id
  dataset_id = google_bigquery_dataset.datasets["raw"].dataset_id
  role       = "roles/bigquery.dataEditor"
  member     = "serviceAccount:${var.worker_sa_email}"
}

resource "google_bigquery_dataset_iam_member" "raw_dbt_viewer" {
  project    = var.project_id
  dataset_id = google_bigquery_dataset.datasets["raw"].dataset_id
  role       = "roles/bigquery.dataViewer"
  member     = "serviceAccount:${var.dbt_sa_email}"
}

resource "google_bigquery_dataset_iam_member" "dbt_editors" {
  for_each   = toset(["seeds", "staging", "intermediate", "marts"])
  project    = var.project_id
  dataset_id = google_bigquery_dataset.datasets[each.value].dataset_id
  role       = "roles/bigquery.dataEditor"
  member     = "serviceAccount:${var.dbt_sa_email}"
}

resource "google_bigquery_dataset_iam_member" "marts_api_viewer" {
  project    = var.project_id
  dataset_id = google_bigquery_dataset.datasets["marts"].dataset_id
  role       = "roles/bigquery.dataViewer"
  member     = "serviceAccount:${var.api_sa_email}"
}
