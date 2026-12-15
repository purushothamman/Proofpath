output "scheduler_jobs" {
  value = [
    google_cloud_scheduler_job.sweep.name,
    google_cloud_scheduler_job.export_profiles.name,
    google_cloud_scheduler_job.dbt_hourly.name,
    google_cloud_scheduler_job.dbt_weekly_refresh.name,
  ]
}
