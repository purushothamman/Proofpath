docker compose ps -a
# ProofPath — Engineering Memory Log

Concise, factual engineering log tracking local environment setup, implementation notes against `ARCHITECTURE.md`, and phase verification status.

---

## 1. Local Environment & Tooling

| Component | Version / Setup | Notes |
|---|---|---|
| OS & Shell | Windows (PowerShell 5.1), workspace under OneDrive | Docker Desktop running Linux containers |
| Docker / Compose | Docker `29.10.1`, Docker Compose `v5.8.1` | BuildKit gRPC file reader fails on OneDrive reparse-point files (`invalid file request Dockerfile`); build the local image with `DOCKER_BUILDKIT=0` (`$env:DOCKER_BUILDKIT='0'; docker build -t proofpath-app:local .`) then start via `docker compose up -d --no-build`. |
| Host Python venv | `.venv` using CPython `3.14.2` | Dev/test tools installed in `.venv\Scripts\` |
| Container Python | `python:3.12-slim` + `uv` (`>=0.5.0`) | Matches `ARCHITECTURE.md` §0.2 (`Python 3.12+`); `uv.lock` generated via container `uv` and committed at repo root |
| Ruff | `0.17.6` | Line length `100`, target `py312` |
| mypy | `2.4.1` | `strict = true` on `proofpath.contracts.*`, `proofpath.ports.*`, `proofpath.db.*` |
| import-linter | `2.17` | Enforces all 4 Appendix D boundary contracts |
| pytest | `9.2.0` | Unit (`tests/unit/`), adversarial RLS (`tests/rls/`), integration (`tests/integration/`) |
| Local Backing Services | `postgres:16-alpine` (`5432`), `gcr.io/google.com/cloudsdktool/google-cloud-cli:emulators` (`8085`), `api` (`8000`), `worker` (`8001`), `local-pusher`, `ui` (`3000` -> nginx `:80`) | Zero GCP credentials required locally (`EXTRACTOR_BACKEND=fake`, `ANALYTICS_BACKEND=jsonl`) |
| Frontend Toolchain | Node `v24.12.0`, npm `11.6.2`, React `19`, TypeScript `5.8` (`strict: true`), Vite `8.4.4`, Tailwind CSS `v4`, Vitest `4.1.12` + RTL | Approved Phase 4 amendment (ADR-07): replaces Streamlit UI with `frontend/` + `Dockerfile.ui` |
| Phase 2 Runtime Deps | `pypdf[crypto]` `7.3.0`, `google-genai` `3.7.0`, `httpx` `0.29.0` (container), `tzdata` `2026.6` | `tzdata` ensures `ZoneInfo("Asia/Kolkata")` works on Windows; `uv.lock` refreshed |

---

## 2. Key Implementation Decisions & Notes Against `ARCHITECTURE.md`

1. **Column-level `GRANT INSERT` compliance (§2.8):**
   - `proofpath_app` has explicit column-level `INSERT` grants on `app.jobs` (13 columns) and `app.users` (15 columns), excluding DB-defaulted columns (`attempt_count`, `replay_count`, `is_cross_student_duplicate`, `user_id`, `token_version`, `failed_login_count`, `created_at`, `updated_at`).
   - `services/submissions.py` (`ING-10`) executes an explicit 13-column parameterized `INSERT INTO app.jobs` **without `RETURNING`** plus `write_audit_log()` **without `RETURNING`**, then reads `created_at` under the student's `jobs_select` RLS policy.
   - `services/admin.py::create_user()` executes an explicit 15-column parameterized `INSERT INTO app.users ... RETURNING user_id` (valid because `admin` satisfies `users_select`).
2. **Failed-login commit semantics (§2.7, §4.5.0):**
   - `services/auth.py::authenticate_user()` executes `app.auth_record_login(...)` inside `auth_session(...)`, exits the transaction block so failed-login counters, 15-minute lockouts, and `AUTH_LOGIN_FAILED` / `AUTH_ACCOUNT_LOCKED` audit rows commit, and raises `ApiError` afterward.
3. **Argon2 `check_needs_rehash` note (§4.2 vs §2.5/§2.7):**
   - All passwords are hashed with `argon2.PasswordHasher()` defaults (`$argon2id$...`). Because §2.5 intentionally omits a user self-update RLS policy on `app.users` and §2.7's `app.auth_record_login()` does not accept a new password hash, transparent on-login rehash is not needed under current defaults and would require a dedicated `SECURITY DEFINER` function in a future migration if Argon2 parameters are ever bumped.
4. **PostgreSQL `inet` IP validation (§2.3, §4.1):**
   - `api/deps.py::get_client_ip()` validates the first `X-Forwarded-For` entry or `request.client.host` with `ipaddress.ip_address(...)`, returning `None` for non-IP values (e.g., Starlette `TestClient`'s `"testclient"` host or malformed proxy headers) so `CAST(:ip AS inet)` never raises `InvalidTextRepresentation`.
5. **Post-publish helper symbol (§2.4):**
   - `proofpath.services.publishing.mark_published()` encapsulates the `system_session` update of `app.jobs.published_at`; `import-linter` enforces that `proofpath.api.routers.*` never imports `proofpath.db.context` directly.
6. **OpenAPI & JSON Schema snapshots (§3.8, §4.1):**
   - `python -m proofpath.cli export-schemas` exports `contracts/jsonschema/{SubmissionEvent,DeadLetterEvent,ExtractedCredential,TenantPolicy}.v1.0.json` and `contracts/openapi.json` (built with `ENVIRONMENT=prod` so the local-only `/v1/dev/blobs/{key:path}` route is excluded from the canonical OpenAPI snapshot).
7. **Single image in Docker Compose (§1.3, Appendix A):**
   - `migrate`, `pubsub-init`, `api`, `worker`, and `local-pusher` share `image: proofpath-app:local` built from `Dockerfile` (which copies `ARCHITECTURE.md` because `pyproject.toml` sets `readme = "ARCHITECTURE.md"`). `.dockerignore` excludes `.venv/`, caches, and `var/`.
8. **API/Worker boundary & typed errors (§3.7, Appendix D):**
   - `ProofPathError` lives in `proofpath.ports.extractor` and is re-exported by `proofpath.worker.errors` so `adapters/gemini_extractor.py` and `adapters/fake_extractor.py` never import `proofpath.worker.*`.
   - `proofpath.worker.main` mounts only `/internal/*`, `/healthz`, and `/readyz`; `/internal/maintenance/sweep` enforces `X-CloudScheduler: true` + `User-Agent: Google-Cloud-Scheduler` (§4.6).
9. **DLQ publish failure rollback vs `trg_jobs_guard` (§1.9.2 W-P, §2.6):**
   - `trg_jobs_guard` forbids decrementing `attempt_count` except on `DEAD_LETTER -> QUEUED` replay. If `DeadLetterEvent` publish fails in W-P, the worker reverts `status` to `QUEUED` (`error_code='DLQ_PUBLISH_FAILED'`) without decrementing `attempt_count`; on retry, `attempt_count >= 5` enters W-5a directly into W-P without re-running extraction.
10. **Admin replay column grants (§1.9.4, §2.8):**
    - `services/replay.py` updates strictly the 9 columns granted to `proofpath_app` on `app.jobs` under `SELECT ... FOR UPDATE`, writes `JOB_REPLAY_REQUESTED` without `RETURNING`, and commits before publishing `submission.replayed` via `publish_and_mark()`.
11. **`GroqExtractor` adapter (`adapters/groq_extractor.py`):**
    - Added optional `EXTRACTOR_BACKEND=groq` (`GROQ_API_KEY` required when enabled, `GROQ_MODEL` default `openai/gpt-oss-20b`) using `httpx.AsyncClient` with single-attempt explicit timeout and strict JSON Schema (`additionalProperties: false`, all properties `required` recursively).
    - `MULTIMODAL` inputs and HTTP `400`/`401`/`403`/`404` map to permanent `LLM_REQUEST_REJECTED` (DLQ); `429` (`LLM_RATE_LIMITED`), `5xx`, and timeouts/connection errors (`LLM_UNAVAILABLE`) are retryable.

12. **Phase 4 React UI Amendment (ADR-07 in `ARCHITECTURE.md`):**
    - Replaced the planned Streamlit UI with a thin **React 19 + TypeScript (strict) + Vite 8 + Tailwind CSS v4** SPA in `frontend/`, built via multi-stage `Dockerfile.ui` (`node:22-alpine` -> `nginx:alpine` reverse-proxying `/v1/*` to `http://api:8000`, exposed on port `3000` in `docker-compose.yml`).
    - JWT is stored strictly in React memory (`AuthContext.tsx`, never `localStorage`/`sessionStorage`/URL), cleared on logout or any `401`, and role routing uses `GET /v1/me` only. `src/proofpath/ui/__init__.py` remains intact to keep the `lint-imports` Thin UI purity contract enforced.

---

## 3. Phase Completion Status & Verification Results

- **Phase 1 (Multi-Tenant OLTP Core, RLS & Async Ingestion):** **COMPLETE & VERIFIED**
- **Phase 2 (Idempotent Worker, Gemini Structured Outputs, Retries, DLQ & Replay):** **COMPLETE & VERIFIED**
- **Phase 3 (OLAP Analytics Warehouse — BigQuery Raw + dbt Core Medallion + Analytics API):** **COMPLETE & VERIFIED**
- **Phase 4 (Thin React 19 UI, `Dockerfile.ui`, BigQuery RAP Macro & Looker Studio Guide):** **COMPLETE & VERIFIED**
- **Phase 5:** Intentionally not built yet (no Terraform, no GitHub Actions CI/CD, no Cloud Monitoring alerts, no load test script).

### Phase 4 Verification Summary
- Frontend (`frontend/`):
  - `npm run typecheck` (`tsc --noEmit`): **PASS**
  - `npm run build` (`tsc --noEmit && vite build`): **PASS** (`dist/` built in 2.54s)
  - `npm test` (`vitest run`): **PASS** (`4 passed` — `GET /v1/me` role routing & empty web storage, `401`/logout JWT clearing, Student upload + 3s polling stopping on terminal status, Officer shortlist `"Machine-verified"`/heatmap/fairness suppression/NAAC CSV, Admin DLQ `error_retryable` sorting/replay/policy/audit)
- Python & Contracts:
  - `ruff check .` / `ruff format --check .`: **PASS** (`All checks passed!`, `82 files already formatted`)
  - `mypy src/proofpath`: **PASS** (`Success: no issues found in 64 source files`)
  - `lint-imports`: **PASS** (`4 kept, 0 broken`)
  - `python -m proofpath.cli export-schemas --check`: **PASS** (`All contract and OpenAPI snapshots match.`)
  - `pytest -v` (live Docker `postgres:16-alpine` + Pub/Sub emulator): **42 passed, 0 failed, 0 skipped**

---

## 4. Exact Commands to Start & Verify Locally (Windows PowerShell)

```powershell
# 1. Build proofpath-app and proofpath-ui images (DOCKER_BUILDKIT=0 avoids OneDrive reparse-point errors)
$env:DOCKER_BUILDKIT = '0'
docker build -t proofpath-app:local .
docker build -f Dockerfile.ui -t proofpath-ui:local .

# 2. Start PostgreSQL 16, Pub/Sub emulator, migrate, pubsub-init, API (:8000), Worker (:8001), local-pusher, and UI (:3000)
docker compose up -d --no-build
docker compose ps -a

# 3. Seed demo-college-a and demo-college-b (idempotent; demo password: DemoPassw0rd!2026)
docker compose exec -T `
  -e OWNER_DATABASE_URL="postgresql+psycopg://proofpath_owner:dev_owner_password_change_me@postgres:5432/proofpath" `
  api python -m proofpath.cli seed-demo

# 4. Open UI & probe endpoints
# UI: http://localhost:3000  |  API docs: http://localhost:8000/docs
Invoke-RestMethod http://localhost:8000/healthz
Invoke-RestMethod http://localhost:8001/healthz

# 5. Run all Frontend + Python checks
Push-Location frontend; npm run typecheck; npm run build; npm test; Pop-Location
.venv\Scripts\ruff.exe check .
.venv\Scripts\ruff.exe format --check .
.venv\Scripts\mypy.exe src/proofpath
.venv\Scripts\lint-imports.exe
.venv\Scripts\python.exe -m proofpath.cli export-schemas --check
.venv\Scripts\pytest.exe -v

# 6. Tear down stack and volumes when finished
docker compose down -v
```

---

## 5. Phase 5 (GCP Terraform, Keyless WIF CI/CD, Observability & Production Hardening)
- **Status:** Complete & verified locally (static checks + 47 Python tests + 4 frontend tests; `terraform` CLI is not installed locally so `terraform fmt -check` runs in GitHub Actions CI).
- **Observability (`src/proofpath/observability/logging.py`):**
  - Single-line JSON structured logging to `stdout` with Cloud Logging `severity`, `logging.googleapis.com/trace` (parsed from `X-Cloud-Trace-Context`), `request_id`, `tenant_id`, and `job_id` via `contextvars`, wired into `proofpath.api.main` and `proofpath.worker.main`.
  - Recursive PII & secret scrubbing (drops `authorization`, `password`, `password_hash`, `jwt`, `access_token`, `email`, `holder_name`, `evidence_snippet`, `gender`, `social_category`, `document_text`, `raw_text`, `extracted_text`, `text`, `groq_api_key`, `gemini_api_key`, `jwt_signing_keys_json`; redacts `Bearer`, JWT `eyJ...`, `$argon2id$`, `gsk_...`, `AIza...`).
- **Cloud Run UI (`Dockerfile.ui`, `frontend/nginx.conf.template`):**
  - Updated `Dockerfile.ui` to use `nginx:alpine` `/etc/nginx/templates/default.conf.template` with `NGINX_ENVSUBST_FILTER=^(PORT|API_BASE_URL)$`, defaulting to `PORT=80` and `API_BASE_URL=http://api:8000` for Docker Compose while supporting `PORT=8080` and HTTPS Cloud Run `proofpath-api` URLs.
- **Terraform (`infra/terraform/`):**
  - `bootstrap/`: enables core APIs, creates versioned tfstate GCS bucket, and configures GitHub Actions Workload Identity Pool & OIDC provider.
  - `modules/`: `project_services` (13 APIs + 3 service identities), `iam` (8 least-privilege SAs + 3 Artifact Registry repos with cleanup policies; zero default Compute SA), `storage` (`${project_id}-proofpath-raw` with uniform access, 7d soft delete, 90d/365d/1825d lifecycle), `pubsub` (`proof-submissions`, `proof-submissions-dlq`, push/reconciler/archive subscriptions, `ttl=""`, 3 service-agent IAM bindings), `sql` (PostgreSQL 16 `ENCRYPTED_ONLY`, `max_connections=25`, `proofpath_owner` only), `secrets` (4 Secret Manager containers; zero secret payloads in state), `bigquery` (5 datasets + 3 raw partitioned/clustered tables), `cloud_run` (`proofpath-api`, IAM-only `proofpath-worker`, `proofpath-ui`, `proofpath-migrate`, `proofpath-dbt`), `scheduler` (4 jobs), `observability` (4 log-based metrics + `ALT-01`..`ALT-08` alerts).
  - `envs/{dev,prod}/`: GCS backend configs and `.tfvars.example` templates.
- **CI/CD, Scripts & Runbook:**
  - `.github/workflows/ci.yml` (Python + Postgres 16, React frontend, dbt parse, Terraform fmt check) and `.github/workflows/deploy.yml` (keyless WIF auth, immutable `@sha256:` image builds for `app`/`ui`/`dbt`, `proofpath-migrate`, ordered `worker -> api -> ui` deploy, `proofpath-dbt`, `scripts/smoke_test.py`).
  - `scripts/init_secrets.sh`, `scripts/smoke_test.py`, `scripts/load_test.py` (100-concurrent burst harness), `docs/RUNBOOK.md`, and `Makefile` (`gcp-pause`, `gcp-resume`, `deploy-smoke`).
