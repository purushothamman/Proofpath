#!/usr/bin/env bash
# Idempotently populate initial Secret Manager versions for ProofPath (§6.6).
# Usage: ./scripts/init_secrets.sh <GCP_PROJECT_ID> [SQL_INSTANCE_NAME]
set -euo pipefail

PROJECT_ID="${1:?Usage: $0 <GCP_PROJECT_ID> [SQL_INSTANCE_NAME]}"
SQL_INSTANCE="${2:-proofpath-pg}"

add_secret_if_empty() {
  local secret_id="$1"
  local value="$2"
  local existing
  existing=$(gcloud secrets versions list "$secret_id" --project="$PROJECT_ID" --limit=1 --format="value(name)" 2>/dev/null || true)
  if [[ -z "$existing" ]]; then
    printf "%s" "$value" | gcloud secrets versions add "$secret_id" --project="$PROJECT_ID" --data-file=- >/dev/null
    echo "Initialized secret: $secret_id"
  else
    echo "Secret already has a version, skipping: $secret_id"
  fi
}

OWNER_PW=$(openssl rand -base64 24 | tr -d '/+=')
APP_PW=$(openssl rand -base64 24 | tr -d '/+=')
WORKER_PW=$(openssl rand -base64 24 | tr -d '/+=')
JWT_KEY_B64=$(openssl rand -base64 32)
JWT_JSON="{\"current_kid\":\"k$(date +%Y%m)\",\"keys\":{\"k$(date +%Y%m)\":\"${JWT_KEY_B64}\"}}"

add_secret_if_empty "proofpath-jwt-signing-keys" "$JWT_JSON"
add_secret_if_empty "proofpath-db-owner-password" "$OWNER_PW"
add_secret_if_empty "proofpath-db-app-password" "$APP_PW"
add_secret_if_empty "proofpath-db-worker-password" "$WORKER_PW"

if gcloud sql instances describe "$SQL_INSTANCE" --project="$PROJECT_ID" >/dev/null 2>&1; then
  OWNER_VAL=$(gcloud secrets versions access latest --secret="proofpath-db-owner-password" --project="$PROJECT_ID")
  gcloud sql users set-password proofpath_owner \
    --instance="$SQL_INSTANCE" \
    --project="$PROJECT_ID" \
    --password="$OWNER_VAL" >/dev/null
  echo "Synchronized proofpath_owner password on Cloud SQL instance: $SQL_INSTANCE"
fi
