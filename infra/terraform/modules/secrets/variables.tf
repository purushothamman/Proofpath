variable "project_id" {
  type = string
}

variable "region" {
  type    = string
  default = "asia-south1"
}

variable "api_sa_email" {
  type = string
}

variable "worker_sa_email" {
  type = string
}

variable "migrate_sa_email" {
  type = string
}
