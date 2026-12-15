variable "project_id" {
  type = string
}

variable "region" {
  type    = string
  default = "asia-south1"
}

variable "worker_sa_email" {
  type = string
}

variable "dbt_sa_email" {
  type = string
}

variable "api_sa_email" {
  type = string
}
