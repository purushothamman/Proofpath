terraform {
  backend "gcs" {
    # Set bucket via: terraform init -backend-config="bucket=<PROJECT_ID>-proofpath-tfstate"
    prefix = "proofpath/prod"
  }
}
