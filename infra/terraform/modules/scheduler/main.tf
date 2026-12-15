resource "google_cloud_scheduler_job" "sweep" {
  project   = var.project_id
  region    = var.region
  name      = "proofpath-sweep"
  schedule  = "*/5 * * * *"
  time_zone = "Etc/UTC"

  http_target {
    http_method = "POST"
    uri         = "${var.worker_url}/internal/maintenance/sweep"
    headers = {
      "X-CloudScheduler" = "true"
      "User-Agent"       = "Google-Cloud-Scheduler"
    }
    oidc_token {
      service_account_email = var.scheduler_sa_email
      audience              = var.worker_url
    }
  }
}

resource "google_cloud_scheduler_job" "export_profiles" {
  project   = var.project_id
  region    = var.region
  name      = "proofpath-export-profiles"
  schedule  = "15 */6 * * *"
  time_zone = "Etc/UTC"

  http_target {
    http_method = "POST"
    uri         = "${var.worker_url}/internal/exports/student-profiles"
    headers = {
      "X-CloudScheduler" = "true"
      "User-Agent"       = "Google-Cloud-Scheduler"
    }
    oidc_token {
      service_account_email = var.scheduler_sa_email
      audience              = var.worker_url
    }
  }
}

resource "google_cloud_scheduler_job" "dbt_hourly" {
  project   = var.project_id
  region    = var.region
  name      = "proofpath-dbt-hourly"
  schedule  = "5 * * * *"
  time_zone = "Etc/UTC"

  http_target {
    http_method = "POST"
    uri         = "https://run.googleapis.com/v2/${var.dbt_job_id}:run"
    oauth_token {
      service_account_email = var.scheduler_sa_email
      scope                 = "https://www.googleapis.com/auth/cloud-platform"
    }
  }
}

resource "google_cloud_scheduler_job" "dbt_weekly_refresh" {
  project   = var.project_id
  region    = var.region
  name      = "proofpath-dbt-weekly-refresh"
  schedule  = "0 2 * * 0"
  time_zone = "Asia/Kolkata"

  http_target {
    http_method = "POST"
    uri         = "https://run.googleapis.com/v2/${var.dbt_job_id}:run"
    headers = {
      "Content-Type" = "application/json"
    }
    body = base64encode(jsonencode({
      overrides = {
        containerOverrides = [{
          args = ["dbt run --target prod --full-refresh --select stg_verification_events+ && dbt test --target prod"]
        }]
      }
    }))
    oauth_token {
      service_account_email = var.scheduler_sa_email
      scope                 = "https://www.googleapis.com/auth/cloud-platform"
    }
  }
}
