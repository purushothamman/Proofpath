resource "google_sql_database_instance" "pg" {
  project             = var.project_id
  name                = var.instance_name
  region              = var.region
  database_version    = "POSTGRES_16"
  deletion_protection = var.deletion_protection

  settings {
    tier                  = var.tier
    availability_type     = var.availability_type
    activation_policy     = var.activation_policy
    disk_type             = "PD_SSD"
    disk_size             = 10
    disk_autoresize       = true
    disk_autoresize_limit = 50

    backup_configuration {
      enabled                        = true
      start_time                     = "21:30"
      point_in_time_recovery_enabled = var.pitr_enabled
      transaction_log_retention_days = 7
    }

    ip_configuration {
      ipv4_enabled = true
      ssl_mode     = "ENCRYPTED_ONLY"
    }

    database_flags {
      name  = "max_connections"
      value = "25"
    }
    database_flags {
      name  = "log_checkpoints"
      value = "on"
    }
    database_flags {
      name  = "log_lock_waits"
      value = "on"
    }
    database_flags {
      name  = "log_temp_files"
      value = "0"
    }
    database_flags {
      name  = "cloudsql.iam_authentication"
      value = "off"
    }
  }
}

resource "google_sql_database" "proofpath" {
  project  = var.project_id
  instance = google_sql_database_instance.pg.name
  name     = "proofpath"
}

resource "google_sql_user" "owner" {
  project  = var.project_id
  instance = google_sql_database_instance.pg.name
  name     = "proofpath_owner"
  password = "BOOTSTRAP_ROTATE_VIA_INIT_SECRETS"

  lifecycle {
    ignore_changes = [password]
  }
}
