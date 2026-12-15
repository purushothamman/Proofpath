variable "project_id" {
  type = string
}

variable "region" {
  type    = string
  default = "asia-south1"
}

variable "github_repo" {
  type = string
}

variable "wif_pool_name" {
  description = "Workload Identity Pool resource name from bootstrap output."
  type        = string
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

variable "db_activation_policy" {
  type    = string
  default = "ALWAYS"
}

variable "alert_email" {
  type    = string
  default = ""
}
