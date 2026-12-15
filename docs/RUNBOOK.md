# ProofPath Operational Runbook

## 1. Initial GCP Bootstrap & Deploy
1. **Bootstrap tfstate & GitHub WIF:**
   ```bash
   cd infra/terraform/bootstrap
   terraform init
   terraform apply -var="project_id=<PROJECT_ID>" -var="github_repo=<OWNER>/<REPO>"
   ```
2. **Provision dev/prod infrastructure:**
   ```bash
   cd ../envs/dev
   terraform init -backend-config="bucket=<PROJECT_ID>-proofpath-tfstate"
   terraform apply -var-file=dev.tfvars
   ```
3. **Initialize Secret Manager secrets (never stored in Terraform state):**
   ```bash
   ./scripts/init_secrets.sh <PROJECT_ID> proofpath-pg
   ```
4. **Run CI/CD deploy workflow** (`.github/workflows/deploy.yml`) or trigger via `workflow_dispatch`.
5. **Run post-deploy smoke test:**
   ```bash
   SMOKE_API_URL=https://<api-url> SMOKE_EMAIL=asha@demo-a.edu.in SMOKE_PASSWORD=<pw> python scripts/smoke_test.py
   ```

## 2. Pause & Resume Dev GCP Environment (Cost Control)
- **Pause** (stops Cloud SQL instance & pauses Cloud Scheduler jobs):
  ```bash
  make gcp-pause GCP_PROJECT=<PROJECT_ID> GCP_REGION=asia-south1
  ```
- **Resume** (starts Cloud SQL instance & resumes Cloud Scheduler jobs):
  ```bash
  make gcp-resume GCP_PROJECT=<PROJECT_ID> GCP_REGION=asia-south1
  ```

## 3. DLQ Inspection & Admin Replay
1. Sign in as tenant `admin` in the React Admin Ops Console (or call `GET /v1/jobs?status=DEAD_LETTER`).
2. Review `error_code` and `error_retryable` (`error_retryable=true` items are sorted first).
3. For transient failures (e.g., `GEMINI_RATE_LIMIT`, `DELIVERY_ATTEMPTS_EXHAUSTED`), trigger single replay (`POST /v1/jobs/{job_id}/replay`) or bulk replay (`POST /v1/jobs:bulk-replay`) with a descriptive `reason`.
4. For `PDF_ENCRYPTED` or `PDF_CORRUPT`, instruct the student to upload an unencrypted/valid PDF.

## 4. JWT Signing Key Rotation (`kid`)
1. Generate a new 32-byte base64 key and add it to `proofpath-jwt-signing-keys` alongside the previous key, setting `current_kid` to the new key ID:
   ```json
   {"current_kid":"k2026b","keys":{"k2026a":"<old>","k2026b":"<new>"}}
   ```
2. Add a new Secret Manager version (`gcloud secrets versions add proofpath-jwt-signing-keys --data-file=-`) and roll `proofpath-api` (`gcloud run services update proofpath-api --region=asia-south1`).
3. Remove the old `kid` after `JWT_ACCESS_TTL_SECONDS` (default 3600s) has elapsed.

## 5. Alert Triage (`ALT-01` .. `ALT-08`)
- **ALT-01 (`dlq_transitions`):** Inspect `DEAD_LETTER` jobs by `error_code`; check Gemini/Vertex AI quota or `DELIVERY_ATTEMPTS_EXHAUSTED`.
- **ALT-02 / ALT-03 (`worker_5xx` / `api_5xx`):** Filter Cloud Logging by `severity>=ERROR` and correlate via `logging.googleapis.com/trace` / `request_id`.
- **ALT-04 (`api_latency p95 > 2s`):** Check Cloud SQL connection pool saturation (`max_connections=25`) or slow BigQuery `/v1/analytics/*` queries.
- **ALT-05 (`pubsub oldest_unacked > 600s`):** Verify `proofpath-worker` max instances / Vertex AI latency; check `/internal/maintenance/sweep` logs.
- **ALT-06 (`sql_cpu > 80%`):** Inspect slow queries / lock waits in Cloud SQL logs (`log_lock_waits=on`).
- **ALT-07 (`analytics_export_failures`):** Check `sa-worker` BigQuery IAM or `raw.verification_events` schema drift; run `proofpath-dbt` after recovery.
- **ALT-08 (`security_events > 5`):** Check for invalid `X-CloudScheduler` callers or token brute-force spikes.
