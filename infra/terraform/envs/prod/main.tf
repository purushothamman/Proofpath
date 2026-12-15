module "project_services" {
  source     = "../../modules/project_services"
  project_id = var.project_id
}

module "iam" {
  source        = "../../modules/iam"
  project_id    = var.project_id
  region        = var.region
  wif_pool_name = var.wif_pool_name
  github_repo   = var.github_repo

  depends_on = [module.project_services]
}

module "storage" {
  source          = "../../modules/storage"
  project_id      = var.project_id
  region          = var.region
  api_sa_email    = module.iam.emails["api"]
  worker_sa_email = module.iam.emails["worker"]

  depends_on = [module.project_services]
}

module "sql" {
  source              = "../../modules/sql"
  project_id          = var.project_id
  region              = var.region
  tier                = "db-g1-small"
  availability_type   = "REGIONAL"
  activation_policy   = var.db_activation_policy
  pitr_enabled        = true
  deletion_protection = true

  depends_on = [module.project_services]
}

module "secrets" {
  source           = "../../modules/secrets"
  project_id       = var.project_id
  region           = var.region
  api_sa_email     = module.iam.emails["api"]
  worker_sa_email  = module.iam.emails["worker"]
  migrate_sa_email = module.iam.emails["migrate"]

  depends_on = [module.project_services]
}

module "bigquery" {
  source          = "../../modules/bigquery"
  project_id      = var.project_id
  region          = var.region
  worker_sa_email = module.iam.emails["worker"]
  dbt_sa_email    = module.iam.emails["dbt"]
  api_sa_email    = module.iam.emails["api"]

  depends_on = [module.project_services]
}

module "cloud_run" {
  source                   = "../../modules/cloud_run"
  project_id               = var.project_id
  region                   = var.region
  environment              = "prod"
  app_image                = var.app_image
  ui_image                 = var.ui_image
  dbt_image                = var.dbt_image
  cloudsql_connection_name = module.sql.connection_name
  raw_bucket_name          = module.storage.raw_bucket_name
  submissions_topic_id     = "projects/${var.project_id}/topics/proof-submissions"
  dlq_topic_id             = "projects/${var.project_id}/topics/proof-submissions-dlq"
  api_sa_email             = module.iam.emails["api"]
  worker_sa_email          = module.iam.emails["worker"]
  ui_sa_email              = module.iam.emails["ui"]
  migrate_sa_email         = module.iam.emails["migrate"]
  dbt_sa_email             = module.iam.emails["dbt"]
  pubsub_push_sa_email     = module.iam.emails["pubsub_push"]
  scheduler_sa_email       = module.iam.emails["scheduler"]
  api_max_instances        = 10
  worker_max_instances     = 10
  ui_max_instances         = 5

  depends_on = [module.secrets, module.bigquery, module.storage, module.sql]
}

module "pubsub" {
  source                     = "../../modules/pubsub"
  project_id                 = var.project_id
  worker_url                 = module.cloud_run.worker_url
  api_sa_email               = module.iam.emails["api"]
  worker_sa_email            = module.iam.emails["worker"]
  pubsub_push_sa_email       = module.iam.emails["pubsub_push"]
  pubsub_push_sa_name        = module.iam.names["pubsub_push"]
  pubsub_service_agent_email = module.project_services.pubsub_service_agent_email
}

module "scheduler" {
  source             = "../../modules/scheduler"
  project_id         = var.project_id
  region             = var.region
  worker_url         = module.cloud_run.worker_url
  dbt_job_id         = module.cloud_run.dbt_job_id
  scheduler_sa_email = module.iam.emails["scheduler"]
}

module "observability" {
  source      = "../../modules/observability"
  project_id  = var.project_id
  alert_email = var.alert_email

  depends_on = [module.project_services]
}
