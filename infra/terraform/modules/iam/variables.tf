variable "project_id" {
  type = string
}

variable "region" {
  type    = string
  default = "asia-south1"
}

variable "wif_pool_name" {
  description = "Full resource name of the Workload Identity Pool from bootstrap."
  type        = string
}

variable "github_repo" {
  description = "GitHub repository in owner/repo format."
  type        = string
}
