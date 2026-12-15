resource "google_pubsub_topic" "submissions" {
  project                    = var.project_id
  name                       = "proof-submissions"
  message_retention_duration = "604800s"
}

resource "google_pubsub_topic" "dlq" {
  project                    = var.project_id
  name                       = "proof-submissions-dlq"
  message_retention_duration = "604800s"
}

resource "google_pubsub_subscription" "worker_push" {
  project              = var.project_id
  name                 = "proof-submissions-worker-push"
  topic                = google_pubsub_topic.submissions.id
  ack_deadline_seconds = 300

  expiration_policy {
    ttl = ""
  }

  retry_policy {
    minimum_backoff = "10s"
    maximum_backoff = "600s"
  }

  dead_letter_policy {
    dead_letter_topic     = google_pubsub_topic.dlq.id
    max_delivery_attempts = 10
  }

  push_config {
    push_endpoint = "${var.worker_url}/internal/worker/consume"
    oidc_token {
      service_account_email = var.pubsub_push_sa_email
      audience              = var.worker_url
    }
  }

  depends_on = [
    google_pubsub_topic_iam_member.agent_dlq_publisher,
    google_service_account_iam_member.agent_token_creator,
  ]
}

resource "google_pubsub_subscription" "dlq_reconciler" {
  project              = var.project_id
  name                 = "proof-submissions-dlq-reconciler"
  topic                = google_pubsub_topic.dlq.id
  ack_deadline_seconds = 60

  expiration_policy {
    ttl = ""
  }

  push_config {
    push_endpoint = "${var.worker_url}/internal/worker/dlq"
    oidc_token {
      service_account_email = var.pubsub_push_sa_email
      audience              = var.worker_url
    }
  }

  depends_on = [google_service_account_iam_member.agent_token_creator]
}

resource "google_pubsub_subscription" "dlq_archive" {
  project                    = var.project_id
  name                       = "proof-submissions-dlq-archive"
  topic                      = google_pubsub_topic.dlq.id
  retain_acked_messages      = true
  message_retention_duration = "604800s"

  expiration_policy {
    ttl = ""
  }
}

# Publishers on proof-submissions
resource "google_pubsub_topic_iam_member" "api_publisher" {
  project = var.project_id
  topic   = google_pubsub_topic.submissions.name
  role    = "roles/pubsub.publisher"
  member  = "serviceAccount:${var.api_sa_email}"
}

resource "google_pubsub_topic_iam_member" "worker_publisher" {
  project = var.project_id
  topic   = google_pubsub_topic.submissions.name
  role    = "roles/pubsub.publisher"
  member  = "serviceAccount:${var.worker_sa_email}"
}

# Pub/Sub service-agent bindings (§6.2)
resource "google_pubsub_topic_iam_member" "agent_dlq_publisher" {
  project = var.project_id
  topic   = google_pubsub_topic.dlq.name
  role    = "roles/pubsub.publisher"
  member  = "serviceAccount:${var.pubsub_service_agent_email}"
}

resource "google_pubsub_subscription_iam_member" "agent_worker_subscriber" {
  project      = var.project_id
  subscription = google_pubsub_subscription.worker_push.name
  role         = "roles/pubsub.subscriber"
  member       = "serviceAccount:${var.pubsub_service_agent_email}"
}

resource "google_service_account_iam_member" "agent_token_creator" {
  service_account_id = var.pubsub_push_sa_name
  role               = "roles/iam.serviceAccountTokenCreator"
  member             = "serviceAccount:${var.pubsub_service_agent_email}"
}
