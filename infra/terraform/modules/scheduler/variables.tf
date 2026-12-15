variable "project_id" {
  type = string
}

variable "region" {
  type    = string
  default = "asia-south1"
}

variable "worker_url" {
  type = string
}

variable "dbt_job_id" {
  type = string
}

variable "scheduler_sa_email" {
  type = string
}
