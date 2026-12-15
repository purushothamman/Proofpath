output "tfstate_bucket" {
  value = google_storage_bucket.tfstate.name
}

output "wif_pool_name" {
  value = google_iam_workload_identity_pool.github.name
}

output "wif_provider_name" {
  value = google_iam_workload_identity_pool_provider.github_actions.name
}
