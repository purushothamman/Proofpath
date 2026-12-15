resource "google_cloud_run_v2_service" "worker" {
  project  = var.project_id
  name     = "proofpath-worker"
  location = var.region
  ingress  = "INGRESS_TRAFFIC_ALL"

  template {
    service_account                  = var.worker_sa_email
    max_instance_request_concurrency = 4
    timeout                          = "330s"

    scaling {
      min_instance_count = 0
      max_instance_count = var.worker_max_instances
    }

    volumes {
      name = "cloudsql"
      cloud_sql_instance {
        instances = [var.cloudsql_connection_name]
      }
    }

    containers {
      image = var.app_image

      resources {
        limits = {
          cpu    = "1"
          memory = "1Gi"
        }
        cpu_idle = true
      }

      volume_mounts {
        name       = "cloudsql"
        mount_path = "/cloudsql"
      }

      env {
        name  = "PROOFPATH_SERVICE"
        value = "worker"
      }
      env {
        name  = "ENVIRONMENT"
        value = var.environment
      }
      env {
        name  = "GCP_PROJECT_ID"
        value = var.project_id
      }
      env {
        name  = "GCP_REGION"
        value = var.region
      }
      env {
        name  = "STORAGE_BACKEND"
        value = "gcs"
      }
      env {
        name  = "RAW_BUCKET_NAME"
        value = var.raw_bucket_name
      }
      env {
        name  = "MESSAGING_BACKEND"
        value = "pubsub"
      }
      env {
        name  = "PUBSUB_SUBSCRIPTIONS_SUBMISSIONS_TOPIC"
        value = var.submissions_topic_id
      }
      env {
        name  = "PUBSUB_SUBMISSIONS_TOPIC"
        value = var.submissions_topic_id
      }
      env {
        name  = "PUBSUB_DLQ_TOPIC"
        value = var.dlq_topic_id
      }
      env {
        name  = "ANALYTICS_BACKEND"
        value = "bigquery"
      }
      env {
        name  = "EXTRACTOR_BACKEND"
        value = "gemini"
      }
      env {
        name  = "GEMINI_BACKEND"
        value = "vertex"
      }
      env {
        name  = "DB_POOL_SIZE"
        value = "3"
      }
      env {
        name = "DB_WORKER_PASSWORD"
        value_source {
          secret_key_ref {
            secret  = "proofpath-db-worker-password"
            version = "latest"
          }
        }
      }

      startup_probe {
        http_get {
          path = "/healthz"
        }
      }
    }
  }
}

# Worker is IAM-only: ONLY sa-pubsub-push and sa-scheduler may invoke it (§6.5)
resource "google_cloud_run_v2_service_iam_member" "worker_pubsub_invoker" {
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.worker.name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${var.pubsub_push_sa_email}"
}

resource "google_cloud_run_v2_service_iam_member" "worker_scheduler_invoker" {
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.worker.name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${var.scheduler_sa_email}"
}

resource "google_cloud_run_v2_service" "api" {
  project  = var.project_id
  name     = "proofpath-api"
  location = var.region
  ingress  = "INGRESS_TRAFFIC_ALL"

  template {
    service_account                  = var.api_sa_email
    max_instance_request_concurrency = 20
    timeout                          = "60s"

    scaling {
      min_instance_count = 0
      max_instance_count = var.api_max_instances
    }

    volumes {
      name = "cloudsql"
      cloud_sql_instance {
        instances = [var.cloudsql_connection_name]
      }
    }

    containers {
      image = var.app_image

      resources {
        limits = {
          cpu    = "1"
          memory = "512Mi"
        }
        cpu_idle = true
      }

      volume_mounts {
        name       = "cloudsql"
        mount_path = "/cloudsql"
      }

      env {
        name  = "PROOFPATH_SERVICE"
        value = "api"
      }
      env {
        name  = "ENVIRONMENT"
        value = var.environment
      }
      env {
        name  = "GCP_PROJECT_ID"
        value = var.project_id
      }
      env {
        name  = "GCP_REGION"
        value = var.region
      }
      env {
        name  = "STORAGE_BACKEND"
        value = "gcs"
      }
      env {
        name  = "RAW_BUCKET_NAME"
        value = var.raw_bucket_name
      }
      env {
        name  = "SIGNING_SERVICE_ACCOUNT_EMAIL"
        value = var.api_sa_email
      }
      env {
        name  = "MESSAGING_BACKEND"
        value = "pubsub"
      }
      env {
        name  = "PUBSUB_SUBMISSIONS_TOPIC"
        value = var.submissions_topic_id
      }
      env {
        name  = "ANALYTICS_BACKEND"
        value = "bigquery"
      }
      env {
        name  = "DB_POOL_SIZE"
        value = "3"
      }
      env {
        name = "JWT_SIGNING_KEYS_JSON"
        value_source {
          secret_key_ref {
            secret  = "proofpath-jwt-signing-keys"
            version = "latest"
          }
        }
      }
      env {
        name = "DB_APP_PASSWORD"
        value_source {
          secret_key_ref {
            secret  = "proofpath-db-app-password"
            version = "latest"
          }
        }
      }

      startup_probe {
        http_get {
          path = "/healthz"
        }
      }
    }
  }
}

resource "google_cloud_run_v2_service_iam_member" "api_public" {
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.api.name
  role     = "roles/run.invoker"
  member   = "allUsers"
}

resource "google_cloud_run_v2_service" "ui" {
  project  = var.project_id
  name     = "proofpath-ui"
  location = var.region
  ingress  = "INGRESS_TRAFFIC_ALL"

  template {
    service_account                  = var.ui_sa_email
    max_instance_request_concurrency = 40
    timeout                          = "60s"

    scaling {
      min_instance_count = 0
      max_instance_count = var.ui_max_instances
    }

    containers {
      image = var.ui_image

      ports {
        container_port = 8080
      }

      resources {
        limits = {
          cpu    = "1"
          memory = "512Mi"
        }
        cpu_idle = true
      }

      env {
        name  = "API_BASE_URL"
        value = google_cloud_run_v2_service.api.uri
      }

      startup_probe {
        http_get {
          path = "/healthz"
        }
      }
    }
  }
}

resource "google_cloud_run_v2_service_iam_member" "ui_public" {
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.ui.name
  role     = "roles/run.invoker"
  member   = "allUsers"
}

resource "google_cloud_run_v2_job" "migrate" {
  project  = var.project_id
  name     = "proofpath-migrate"
  location = var.region

  template {
    template {
      service_account = var.migrate_sa_email
      timeout         = "300s"
      max_retries     = 1

      volumes {
        name = "cloudsql"
        cloud_sql_instance {
          instances = [var.cloudsql_connection_name]
        }
      }

      containers {
        image   = var.app_image
        command = ["sh", "-c"]
        args    = ["python -m proofpath.cli db-bootstrap && alembic upgrade head"]

        resources {
          limits = {
            cpu    = "1"
            memory = "512Mi"
          }
        }

        volume_mounts {
          name       = "cloudsql"
          mount_path = "/cloudsql"
        }

        env {
          name = "DB_APP_PASSWORD"
          value_source {
            secret_key_ref {
              secret  = "proofpath-db-app-password"
              version = "latest"
            }
          }
        }
        env {
          name = "DB_WORKER_PASSWORD"
          value_source {
            secret_key_ref {
              secret  = "proofpath-db-worker-password"
              version = "latest"
            }
          }
        }
      }
    }
  }
}

resource "google_cloud_run_v2_job" "dbt" {
  project  = var.project_id
  name     = "proofpath-dbt"
  location = var.region

  template {
    template {
      service_account = var.dbt_sa_email
      timeout         = "900s"
      max_retries     = 1

      containers {
        image   = var.dbt_image
        command = ["sh", "-c"]
        args    = ["dbt seed --target prod && dbt run --target prod && dbt test --target prod"]

        resources {
          limits = {
            cpu    = "1"
            memory = "1Gi"
          }
        }

        env {
          name  = "GCP_PROJECT_ID"
          value = var.project_id
        }
        env {
          name  = "GCP_REGION"
          value = var.region
        }
      }
    }
  }
}
