variable "project_id" {
  type = string
}

variable "region" {
  type    = string
  default = "asia-south1"
}

variable "raw_retention_days" {
  type    = number
  default = 1825
}

variable "api_sa_email" {
  type = string
}

variable "worker_sa_email" {
  type = string
}
