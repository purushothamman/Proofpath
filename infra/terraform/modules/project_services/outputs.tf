output "pubsub_service_agent_email" {
  value = google_project_service_identity.pubsub.email
}

output "sqladmin_service_agent_email" {
  value = google_project_service_identity.sqladmin.email
}

output "run_service_agent_email" {
  value = google_project_service_identity.run.email
}
