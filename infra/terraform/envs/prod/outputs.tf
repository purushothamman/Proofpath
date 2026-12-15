output "api_url" {
  value = module.cloud_run.api_url
}

output "worker_url" {
  value = module.cloud_run.worker_url
}

output "ui_url" {
  value = module.cloud_run.ui_url
}

output "cloudsql_connection_name" {
  value = module.sql.connection_name
}

output "raw_bucket_name" {
  value = module.storage.raw_bucket_name
}

output "ci_service_account_email" {
  value = module.iam.emails["ci"]
}
