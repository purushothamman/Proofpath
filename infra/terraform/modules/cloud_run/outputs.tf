output "api_url" {
  value = google_cloud_run_v2_service.api.uri
}

output "worker_url" {
  value = google_cloud_run_v2_service.worker.uri
}

output "ui_url" {
  value = google_cloud_run_v2_service.ui.uri
}

output "migrate_job_name" {
  value = google_cloud_run_v2_job.migrate.name
}

output "dbt_job_id" {
  value = google_cloud_run_v2_job.dbt.id
}
