locals {
  service_accounts = {
    api         = { account_id = "sa-api", display_name = "ProofPath Public API" }
    worker      = { account_id = "sa-worker", display_name = "ProofPath Extraction Worker" }
    ui          = { account_id = "sa-ui", display_name = "ProofPath React UI" }
    migrate     = { account_id = "sa-migrate", display_name = "ProofPath Alembic Migrator" }
    dbt         = { account_id = "sa-dbt", display_name = "ProofPath dbt Runner" }
    pubsub_push = { account_id = "sa-pubsub-push", display_name = "ProofPath Pub/Sub Push Invoker" }
    scheduler   = { account_id = "sa-scheduler", display_name = "ProofPath Cloud Scheduler" }
    ci          = { account_id = "sa-ci", display_name = "ProofPath GitHub CI/CD" }
  }

  ar_repos = toset(["proofpath-app", "proofpath-ui", "proofpath-dbt"])
}

resource "google_service_account" "sa" {
  for_each     = local.service_accounts
  project      = var.project_id
  account_id   = each.value.account_id
  display_name = each.value.display_name
}

# --- sa-api ---
resource "google_project_iam_member" "api_roles" {
  for_each = toset([
    "roles/cloudsql.client",
    "roles/bigquery.jobUser",
    "roles/logging.logWriter",
  ])
  project = var.project_id
  role    = each.value
  member  = "serviceAccount:${google_service_account.sa["api"].email}"
}

resource "google_service_account_iam_member" "api_sign_blob" {
  service_account_id = google_service_account.sa["api"].name
  role               = "roles/iam.serviceAccountTokenCreator"
  member             = "serviceAccount:${google_service_account.sa["api"].email}"
}

# --- sa-worker ---
resource "google_project_iam_member" "worker_roles" {
  for_each = toset([
    "roles/cloudsql.client",
    "roles/aiplatform.user",
    "roles/logging.logWriter",
  ])
  project = var.project_id
  role    = each.value
  member  = "serviceAccount:${google_service_account.sa["worker"].email}"
}

# --- sa-ui (zero data-plane roles) ---
resource "google_project_iam_member" "ui_logging" {
  project = var.project_id
  role    = "roles/logging.logWriter"
  member  = "serviceAccount:${google_service_account.sa["ui"].email}"
}

# --- sa-migrate ---
resource "google_project_iam_member" "migrate_roles" {
  for_each = toset([
    "roles/cloudsql.client",
    "roles/logging.logWriter",
  ])
  project = var.project_id
  role    = each.value
  member  = "serviceAccount:${google_service_account.sa["migrate"].email}"
}

# --- sa-dbt ---
resource "google_project_iam_member" "dbt_roles" {
  for_each = toset([
    "roles/bigquery.jobUser",
    "roles/logging.logWriter",
  ])
  project = var.project_id
  role    = each.value
  member  = "serviceAccount:${google_service_account.sa["dbt"].email}"
}

# --- sa-scheduler ---
resource "google_project_iam_member" "scheduler_run_jobs" {
  project = var.project_id
  role    = "roles/run.developer"
  member  = "serviceAccount:${google_service_account.sa["scheduler"].email}"
}

resource "google_service_account_iam_member" "scheduler_act_as_dbt" {
  service_account_id = google_service_account.sa["dbt"].name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${google_service_account.sa["scheduler"].email}"
}

# --- sa-ci ---
resource "google_project_iam_member" "ci_roles" {
  for_each = toset([
    "roles/artifactregistry.writer",
    "roles/run.developer",
    "roles/logging.logWriter",
  ])
  project = var.project_id
  role    = each.value
  member  = "serviceAccount:${google_service_account.sa["ci"].email}"
}

resource "google_service_account_iam_member" "ci_act_as_runtime" {
  for_each           = toset(["api", "worker", "ui", "migrate", "dbt"])
  service_account_id = google_service_account.sa[each.key].name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${google_service_account.sa["ci"].email}"
}

resource "google_service_account_iam_member" "ci_wif" {
  service_account_id = google_service_account.sa["ci"].name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${var.wif_pool_name}/attribute.repository/${var.github_repo}"
}

# --- Artifact Registry repositories (§6.1) ---
resource "google_artifact_registry_repository" "repos" {
  for_each      = local.ar_repos
  project       = var.project_id
  location      = var.region
  repository_id = each.value
  format        = "DOCKER"
  description   = "Docker images for ${each.value}"

  cleanup_policies {
    id     = "delete-untagged-7d"
    action = "DELETE"
    condition {
      tag_state  = "UNTAGGED"
      older_than = "604800s"
    }
  }

  cleanup_policies {
    id     = "keep-10-recent"
    action = "KEEP"
    most_recent_versions {
      keep_count = 10
    }
  }
}
