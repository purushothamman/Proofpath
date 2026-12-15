locals {
  secret_ids = toset([
    "proofpath-jwt-signing-keys",
    "proofpath-db-owner-password",
    "proofpath-db-app-password",
    "proofpath-db-worker-password",
  ])

  accessors = {
    jwt_api        = { secret = "proofpath-jwt-signing-keys", member = "serviceAccount:${var.api_sa_email}" }
    owner_migrate  = { secret = "proofpath-db-owner-password", member = "serviceAccount:${var.migrate_sa_email}" }
    app_api        = { secret = "proofpath-db-app-password", member = "serviceAccount:${var.api_sa_email}" }
    app_migrate    = { secret = "proofpath-db-app-password", member = "serviceAccount:${var.migrate_sa_email}" }
    worker_worker  = { secret = "proofpath-db-worker-password", member = "serviceAccount:${var.worker_sa_email}" }
    worker_migrate = { secret = "proofpath-db-worker-password", member = "serviceAccount:${var.migrate_sa_email}" }
  }
}

resource "google_secret_manager_secret" "secrets" {
  for_each  = local.secret_ids
  project   = var.project_id
  secret_id = each.value

  replication {
    user_managed {
      replicas {
        location = var.region
      }
    }
  }
}

resource "google_secret_manager_secret_iam_member" "access" {
  for_each  = local.accessors
  project   = var.project_id
  secret_id = google_secret_manager_secret.secrets[each.value.secret].secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = each.value.member
}
