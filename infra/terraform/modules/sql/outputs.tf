output "connection_name" {
  value = google_sql_database_instance.pg.connection_name
}

output "instance_name" {
  value = google_sql_database_instance.pg.name
}

output "database_name" {
  value = google_sql_database.proofpath.name
}
