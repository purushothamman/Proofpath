variable "project_id" {
  type = string
}

variable "alert_email" {
  description = "Optional email address for Cloud Monitoring alert notifications."
  type        = string
  default     = ""
}
