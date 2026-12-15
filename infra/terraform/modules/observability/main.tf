locals {
  notification_channels = var.alert_email != "" ? [google_monitoring_notification_channel.email[0].id] : []

  log_metrics = {
    dlq_transitions = {
      name        = "proofpath/dlq_transitions"
      description = "Count of jobs entering DEAD_LETTER"
      filter      = "jsonPayload.event_code=\"JOB_DEAD_LETTERED\""
    }
    dlq_orphan_messages = {
      name        = "proofpath/dlq_orphan_messages"
      description = "Count of orphan DLQ messages without a matching job"
      filter      = "jsonPayload.event_code=\"DLQ_ORPHAN_MESSAGE\""
    }
    analytics_export_failures = {
      name        = "proofpath/analytics_export_failures"
      description = "Count of BigQuery analytics export failures"
      filter      = "jsonPayload.event_code=\"ANALYTICS_EXPORT_FAILED\""
    }
    security_events = {
      name        = "proofpath/security_events"
      description = "Count of security-relevant events (unexpected scheduler, invalid token bursts)"
      filter      = "jsonPayload.event_code=~\"^SECURITY_\""
    }
  }
}

resource "google_monitoring_notification_channel" "email" {
  count        = var.alert_email != "" ? 1 : 0
  project      = var.project_id
  display_name = "ProofPath Ops Email"
  type         = "email"
  labels = {
    email_address = var.alert_email
  }
}

resource "google_logging_metric" "counters" {
  for_each    = local.log_metrics
  project     = var.project_id
  name        = each.value.name
  description = each.value.description
  filter      = each.value.filter

  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "INT64"
  }
}

# ALT-01: DLQ non-empty / new DLQ transitions
resource "google_monitoring_alert_policy" "alt_01_dlq" {
  project               = var.project_id
  display_name          = "ALT-01: ProofPath DLQ transitions"
  combiner              = "OR"
  notification_channels = local.notification_channels

  conditions {
    display_name = "DLQ transitions > 0 in 5m"
    condition_threshold {
      filter          = "metric.type=\"logging.googleapis.com/user/proofpath/dlq_transitions\" resource.type=\"cloud_run_revision\""
      duration        = "0s"
      comparison      = "COMPARISON_GT"
      threshold_value = 0
      aggregations {
        alignment_period   = "300s"
        per_series_aligner = "ALIGN_SUM"
      }
    }
  }
}

# ALT-02: Worker 5xx spike
resource "google_monitoring_alert_policy" "alt_02_worker_5xx" {
  project               = var.project_id
  display_name          = "ALT-02: ProofPath Worker 5xx spike"
  combiner              = "OR"
  notification_channels = local.notification_channels

  conditions {
    display_name = "Worker 5xx count > 5 in 5m"
    condition_threshold {
      filter          = "metric.type=\"run.googleapis.com/request_count\" resource.type=\"cloud_run_revision\" resource.labels.service_name=\"proofpath-worker\" metric.labels.response_code_class=\"5xx\""
      duration        = "60s"
      comparison      = "COMPARISON_GT"
      threshold_value = 5
      aggregations {
        alignment_period   = "300s"
        per_series_aligner = "ALIGN_SUM"
      }
    }
  }
}

# ALT-03: API 5xx spike
resource "google_monitoring_alert_policy" "alt_03_api_5xx" {
  project               = var.project_id
  display_name          = "ALT-03: ProofPath API 5xx spike"
  combiner              = "OR"
  notification_channels = local.notification_channels

  conditions {
    display_name = "API 5xx count > 5 in 5m"
    condition_threshold {
      filter          = "metric.type=\"run.googleapis.com/request_count\" resource.type=\"cloud_run_revision\" resource.labels.service_name=\"proofpath-api\" metric.labels.response_code_class=\"5xx\""
      duration        = "60s"
      comparison      = "COMPARISON_GT"
      threshold_value = 5
      aggregations {
        alignment_period   = "300s"
        per_series_aligner = "ALIGN_SUM"
      }
    }
  }
}

# ALT-04: API latency p95 > 2000ms
resource "google_monitoring_alert_policy" "alt_04_api_latency" {
  project               = var.project_id
  display_name          = "ALT-04: ProofPath API p95 latency > 2s"
  combiner              = "OR"
  notification_channels = local.notification_channels

  conditions {
    display_name = "API request latency p95 > 2000ms"
    condition_threshold {
      filter          = "metric.type=\"run.googleapis.com/request_latencies\" resource.type=\"cloud_run_revision\" resource.labels.service_name=\"proofpath-api\""
      duration        = "300s"
      comparison      = "COMPARISON_GT"
      threshold_value = 2000
      aggregations {
        alignment_period   = "300s"
        per_series_aligner = "ALIGN_PERCENTILE_95"
      }
    }
  }
}

# ALT-05: Pub/Sub oldest unacked message age > 600s
resource "google_monitoring_alert_policy" "alt_05_pubsub_backlog" {
  project               = var.project_id
  display_name          = "ALT-05: ProofPath Pub/Sub oldest unacked > 10m"
  combiner              = "OR"
  notification_channels = local.notification_channels

  conditions {
    display_name = "Oldest unacked message age > 600s"
    condition_threshold {
      filter          = "metric.type=\"pubsub.googleapis.com/subscription/oldest_unacked_message_age\" resource.type=\"pubsub_subscription\" resource.labels.subscription_id=\"proof-submissions-worker-push\""
      duration        = "120s"
      comparison      = "COMPARISON_GT"
      threshold_value = 600
      aggregations {
        alignment_period   = "300s"
        per_series_aligner = "ALIGN_MAX"
      }
    }
  }
}

# ALT-06: Cloud SQL CPU utilization > 80%
resource "google_monitoring_alert_policy" "alt_06_sql_cpu" {
  project               = var.project_id
  display_name          = "ALT-06: ProofPath Cloud SQL CPU > 80%"
  combiner              = "OR"
  notification_channels = local.notification_channels

  conditions {
    display_name = "Cloud SQL CPU > 0.80"
    condition_threshold {
      filter          = "metric.type=\"cloudsql.googleapis.com/database/cpu/utilization\" resource.type=\"cloudsql_database\""
      duration        = "300s"
      comparison      = "COMPARISON_GT"
      threshold_value = 0.8
      aggregations {
        alignment_period   = "300s"
        per_series_aligner = "ALIGN_MEAN"
      }
    }
  }
}

# ALT-07: Analytics export failures > 0
resource "google_monitoring_alert_policy" "alt_07_analytics_export" {
  project               = var.project_id
  display_name          = "ALT-07: ProofPath BigQuery export failures"
  combiner              = "OR"
  notification_channels = local.notification_channels

  conditions {
    display_name = "Analytics export failures > 0 in 5m"
    condition_threshold {
      filter          = "metric.type=\"logging.googleapis.com/user/proofpath/analytics_export_failures\" resource.type=\"cloud_run_revision\""
      duration        = "0s"
      comparison      = "COMPARISON_GT"
      threshold_value = 0
      aggregations {
        alignment_period   = "300s"
        per_series_aligner = "ALIGN_SUM"
      }
    }
  }
}

# ALT-08: Security events > 5 in 5m
resource "google_monitoring_alert_policy" "alt_08_security" {
  project               = var.project_id
  display_name          = "ALT-08: ProofPath security events spike"
  combiner              = "OR"
  notification_channels = local.notification_channels

  conditions {
    display_name = "Security events > 5 in 5m"
    condition_threshold {
      filter          = "metric.type=\"logging.googleapis.com/user/proofpath/security_events\" resource.type=\"cloud_run_revision\""
      duration        = "0s"
      comparison      = "COMPARISON_GT"
      threshold_value = 5
      aggregations {
        alignment_period   = "300s"
        per_series_aligner = "ALIGN_SUM"
      }
    }
  }
}
