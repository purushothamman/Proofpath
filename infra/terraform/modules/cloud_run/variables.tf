variable "project_id" {
  type = string
}

variable "region" {
  type    = string
  default = "asia-south1"
}

variable "environment" {
  type    = string
  default = "dev"
}

variable "app_image" {
  type = string
}

variable "ui_image" {
  type = string
}

variable "dbt_image" {
  type = string
}

variable "cloudsql_connection_name" {
  type = string
}

variable "raw_bucket_name" {
  type = string
}

variable "submissions_topic_id" {
  type = string
}

variable "dlq_topic_id" {
  type = string
}

variable "api_sa_email" {
  type = string
}

variable "worker_sa_email" {
  type = string
}

variable "ui_sa_email" {
  type = string
}

variable "migrate_sa_email" {
  type = string
}

variable "dbt_sa_email" {
  type = string
}

variable "pubsub_push_sa_email" {
  type = string
}

variable "scheduler_sa_email" {
  type = string
}

variable "api_max_instances" {
  type    = number
  default = 3
}

variable "worker_max_instances" {
  type    = number
  default = 3
}

variable "ui_max_instances" {
  type    = number
  default = 2
}
