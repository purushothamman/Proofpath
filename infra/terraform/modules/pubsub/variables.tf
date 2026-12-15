variable "project_id" {
  type = string
}

variable "worker_url" {
  description = "Base HTTPS URL of proofpath-worker Cloud Run service."
  type        = string
}

variable "api_sa_email" {
  type = string
}

variable "worker_sa_email" {
  type = string
}

variable "pubsub_push_sa_email" {
  type = string
}

variable "pubsub_push_sa_name" {
  type = string
}

variable "pubsub_service_agent_email" {
  type = string
}
