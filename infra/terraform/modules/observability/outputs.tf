output "alert_policy_ids" {
  value = [
    google_monitoring_alert_policy.alt_01_dlq.id,
    google_monitoring_alert_policy.alt_02_worker_5xx.id,
    google_monitoring_alert_policy.alt_03_api_5xx.id,
    google_monitoring_alert_policy.alt_04_api_latency.id,
    google_monitoring_alert_policy.alt_05_pubsub_backlog.id,
    google_monitoring_alert_policy.alt_06_sql_cpu.id,
    google_monitoring_alert_policy.alt_07_analytics_export.id,
    google_monitoring_alert_policy.alt_08_security.id,
  ]
}
