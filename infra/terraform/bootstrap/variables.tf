variable "project_id" {
  description = "GCP project ID hosting ProofPath."
  type        = string
}

variable "region" {
  description = "Primary GCP region (default asia-south1)."
  type        = string
  default     = "asia-south1"
}

variable "github_repo" {
  description = "GitHub repository in owner/repo format authorized via Workload Identity Federation."
  type        = string
}
