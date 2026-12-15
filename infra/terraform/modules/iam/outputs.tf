output "emails" {
  value = { for k, v in google_service_account.sa : k => v.email }
}

output "names" {
  value = { for k, v in google_service_account.sa : k => v.name }
}

output "artifact_registry_repos" {
  value = { for k, v in google_artifact_registry_repository.repos : k => "${var.region}-docker.pkg.dev/${var.project_id}/${v.repository_id}" }
}
