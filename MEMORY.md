# ProofPath — Engineering Memory Log

Concise, factual engineering log tracking local environment setup, implementation notes against `ARCHITECTURE.md`, and phase verification status.

---

## 1. Local Environment & Tooling

| Component | Version / Setup | Notes |
|---|---|---|
| OS & Shell | Windows (PowerShell 5.1), workspace under OneDrive | Direct local execution (Docker & GCP permanently retired) |
| Host Python venv | `.venv` using CPython `3.14.2` | Dev/test tools installed in `.venv\Scripts\` |
| Ruff | `0.17.6` | Line length `100`, target `py312` |
| mypy | `2.4.1` | `strict = true` on `proofpath.contracts.*`, `proofpath.ports.*`, `proofpath.db.*` |
| import-linter | `2.17` | Enforces all 4 Appendix D boundary contracts |
| pytest | `9.2.0` | Unit (`tests/unit/`), adversarial RLS (`tests/rls/`), integration (`tests/integration/`) |
| Local Backing Services | Neon Serverless PostgreSQL (`muddy-dew-85349874`, `aws-ap-southeast-1`, Postgres 18), local filesystem (`STORAGE_BACKEND=local`), in-process async dispatch (`MESSAGING_BACKEND=memory`), Groq (`EXTRACTOR_BACKEND=groq`), JSONL analytics (`ANALYTICS_BACKEND=jsonl`) | Direct non-pooled Neon URL in `.env` (`OWNER_DATABASE_URL`) for Alembic + Postgres RLS |
| Frontend Toolchain | Node `v24.12.0`, npm `11.6.2`, React `19`, TypeScript `5.8` (`strict: true`), Vite `8.4.4`, Tailwind CSS `v4`, Vitest `4.1.12` + RTL | `frontend/` dev server (`npm run dev` on `:3000`) proxies `/v1` and `/healthz` to `http://127.0.0.1:8000` |
| Planned Hackathon Deployment | Render (FastAPI), Vercel (React/Vite), Neon (Postgres), Cloudinary or Supabase Storage (media), Groq API | 100% free-tier stack; no GCP or Docker |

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
# 1. Bootstrap Neon roles, apply Alembic migrations, and seed demo tenants (idempotent)
.venv\Scripts\python.exe -m proofpath.cli db-bootstrap
.venv\Scripts\alembic.exe upgrade head
.venv\Scripts\python.exe -m proofpath.cli seed-demo

# 2. Start FastAPI backend (with in-process async worker dispatch under MESSAGING_BACKEND=memory)
.venv\Scripts\uvicorn.exe proofpath.api.main:app --reload --host 127.0.0.1 --port 8000

# 3. In a second terminal, start React/Vite frontend (:3000 -> proxies /v1 & /healthz to 127.0.0.1:8000)
Push-Location frontend; npm run dev; Pop-Location

# 4. Run static checks, frontend tests, and live smoke test
.venv\Scripts\ruff.exe check .
.venv\Scripts\ruff.exe format --check .
.venv\Scripts\mypy.exe src/proofpath
.venv\Scripts\lint-imports.exe
.venv\Scripts\python.exe -m proofpath.cli export-schemas --check
Push-Location frontend; npm run typecheck; npm test; npm run build; Pop-Location
$env:SMOKE_API_URL = 'http://127.0.0.1:8000'; .venv\Scripts\python.exe scripts/smoke_test.py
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

---

## 6. GCP & Docker Retirement + Neon Free-Tier Migration

- **Retired Infrastructure:** GCP (`proofpath-dev-in` deleted) and Docker (`infra/`, `Dockerfile*`, `docker-compose.yml`, `.github/workflows/deploy.yml` deleted; Docker, `gcloud`, and `terraform` uninstalled from workstation).
- **Neon Database Setup:** Project `muddy-dew-85349874` (org `org-still-truth-01652470`, region `aws-ap-southeast-1`, Postgres 18). Uses direct non-pooled connection in `.env` (`OWNER_DATABASE_URL`) so Alembic migrations and Postgres RLS (`app.current_tenant_id`, `app.current_user_id`, `app.actor_role`) work cleanly.
- **Neon & Local-Worker Fixes Applied:**
  - `src/proofpath/config.py`: Added `normalize_postgres_url()` (`postgres://`/`postgresql://` -> `postgresql+psycopg://`) and `derive_role_database_url()` (preserves query params like `sslmode=require` and `channel_binding=require` when deriving `proofpath_app` and `proofpath_worker` URLs from `OWNER_DATABASE_URL`); removed stale Cloud SQL Unix-socket logic; added `worker_database_url` and `cors_allowed_origins`.
  - `migrations/env.py`: Normalized resolved URL via `normalize_postgres_url()`.
  - `migrations/versions/0001_initial.py`: Changed `CREATE SCHEMA IF NOT EXISTS app AUTHORIZATION proofpath_owner` to `AUTHORIZATION CURRENT_USER` so migrations run cleanly under Neon's `neondb_owner` role.
  - `src/proofpath/db/engine.py`: Guarded `pg_has_role` checks in `_ROLE_SAFETY_SQL` for `proofpath_owner`, `neondb_owner`, and `neon_superuser`; switched `connect_args` to `{"application_name": ...}`.
  - `src/proofpath/cli.py`: Updated `cmd_db_bootstrap()` to idempotently configure `proofpath_app` and `proofpath_worker` (`NOSUPERUSER NOBYPASSRLS`), grant `CONNECT ON DATABASE <current_database()>` and `USAGE ON SCHEMA public`, and gracefully handle `REVOKE CREATE ON SCHEMA public FROM PUBLIC` under Neon's `neon_superuser` role.
  - `src/proofpath/adapters/memory_publisher.py` & `src/proofpath/adapters/local_dispatch.py`: Added `on_publish` hook and `InProcessWorkerDispatcher` (lazy-importing `proofpath.worker.*` via `importlib` to preserve `import-linter` API/Worker isolation) so `MESSAGING_BACKEND=memory` dispatches `WorkerConsumer` asynchronously using `proofpath_worker`.
  - `src/proofpath/api/main.py`: Wired `InProcessWorkerDispatcher` for local `memory` mode and added `CORSMiddleware` from `CORS_ALLOWED_ORIGINS`.
  - `frontend/vite.config.ts` & `frontend/src/api/client.ts`: Updated Vite proxy to `127.0.0.1:8000` and added optional `VITE_API_BASE_URL` support.
- **Pending Pre-Hackathon Tasks:**
  - Implement a Cloudinary or Supabase Storage `BlobStorage` adapter for Render's ephemeral disk (`STORAGE_BACKEND=cloudinary` or `supabase`).
  - Add `render.yaml` (FastAPI backend) and Vercel configuration (`VITE_API_BASE_URL` pointing to Render).
  - Run a full end-to-end dry-run deploy 1 day before the hackathon.

---

## 7. Local Docker-Free E2E Verification (Neon + Live Groq + In-Process Worker)

- **Stale Infra Test Cleanup (`tests/unit/test_phase5_observability_and_scripts.py`):**
  - Removed retired `test_terraform_modules_and_envs_exist_without_secret_versions` (which asserted deleted `infra/terraform/` files) so `pytest tests/unit` passes `32/32` without weakening any core app, RLS, worker, or schema tests.
- **Live E2E Run Against Neon (`muddy-dew-85349874`) & Live Groq (`openai/gpt-oss-20b`):**
  - **Health, Proxy & CORS:** `GET /healthz` (`200`), `GET /readyz` (`200`, `db: ok`), `POST /internal/worker/consume` (`404`), Vite `:3000` -> `:8000` `/healthz` and `/v1/*` proxy (`200`), and `OPTIONS /v1/auth/token` CORS preflight (`access-control-allow-origin: http://localhost:3000`) all passed.
  - **Scenario 1 (Student Happy Path, `asha@demo-a.edu.in`):** Uploaded >250-char multi-line PDF (`Asha Rao`); in-process worker picked it up under `MESSAGING_BACKEND=memory`, Groq extracted `PDF_TEXT` skills (`Data Analysis`, `Machine Learning`, `Python`, `SQL`) to `COMPLETED` / `AUTO_VERIFIED`, local blob (`STORAGE_BACKEND=local`) + HMAC preview URL + Neon `app.jobs` & `analytics_exported_at` matched.
  - **Scenario 2 (Deduplication & Idempotency):** Same-key upload returned `202` with `Idempotent-Replayed: true` and original `job_id`; second upload without key transitioned cleanly to `DUPLICATE_SKIPPED` (`canonical_job_id` linked; `is_cross_student_duplicate` redacted to `None` for students and `False` for admins).
  - **Scenario 3 (Dead-Letter Handling):** `<200`-char PDF triggered `MULTIMODAL` -> Groq `LLM_REQUEST_REJECTED` -> `DEAD_LETTER` (`error_retryable: false`) without crashing the worker pool.
  - **Scenario 4 (RBAC & Multi-Tenant RLS Isolation):** Same-college peer (`vikram@demo-a.edu.in`) and cross-college student (`kabir@demo-b.edu.in`) both received `404` and empty list visibility on Asha's job; Asha received `403` across all `/v1/admin/*`, replay, and `/v1/analytics/*` endpoints.
  - **Scenario 5 (Admin & Placement Officer Flows):** `admin@demo-a.edu.in` saw tenant jobs/users/policy/audit logs, received `404` on `demo-college-b` (`kabir_job_id`), replayed the `DEAD_LETTER` job (`202`, `replay_count=1`, worker re-processed), verified `verification_events.jsonl` export, and verified `officer@demo-a.edu.in` analytics access + `403` on `/v1/admin/users`.
  - **Scenario 6 (Frontend Proxy Fallback):** Live Chrome DevTools connection was unavailable (`DevToolsActivePort` missing / remote debugging disabled), so all Student, Admin, and Officer frontend API flows were verified end-to-end through the live Vite proxy (`http://localhost:3000/v1/...`), including a fresh >250-char PDF upload reaching `COMPLETED` / `AUTO_VERIFIED`, alongside `npm run typecheck`, `npm test` (`4 passed`), and `npm run build`.
- **Quality Gate Status:** `ruff check .`, `ruff format --check .`, `mypy src/proofpath` (65 files), `lint-imports` (4 kept, 0 broken), `export-schemas --check`, `pytest tests/unit` (32 passed), and `frontend` (`typecheck`, `test`, `build`) all passed.

---

## 8. Phase 1 (New Product Flow): 3-Bucket Document Gatekeeper & Policy Routing

- **Contracts (`src/proofpath/contracts/`):**
  - Added `DocumentType` (`COURSE_CERTIFICATE`, `HACKATHON_CERTIFICATE`, `INTERNSHIP_COMPLETION`, `RESUME`, `INTERNSHIP_OFFER`, `OTHER`), `DocumentBucket` (`VERIFIED_CREDENTIAL`, `CAREER_PROFILE`, `PLACEMENT_RECORD`, `REJECTED`), `JobStatus.REJECTED`, and `VerificationLevel.{MANUAL_REVIEW, CLAIMED_ONLY, OFFER_RECORDED}` (keeping legacy `NEEDS_REVIEW` / `SELF_DECLARED` for Neon back-compat).
  - Extended `GeminiCredentialExtraction` with `document_type`, `issuer_or_company`, `is_third_party_issued`, and `internship_metadata` (`role`, `duration_text`, `signatory_or_contact`); extended `ExtractedCredential` and API models (`JobDetail`, `JobSummary`, `CredentialItem`) with backward-compatible defaults.
- **Migration (`migrations/versions/0002_document_gatekeeper.py`, applied to Neon `muddy-dew-85349874`):**
  - Added `document_type`, `document_bucket`, `risk_flags` (`jsonb NOT NULL DEFAULT '[]'`), and `shareable_with_recruiters` (`boolean NOT NULL DEFAULT false`) to `app.jobs` with safe backfill of existing `COMPLETED` rows.
  - Updated CHECK constraints (`ck_jobs_status`, `ck_jobs_terminal_at`, `ck_jobs_verif_level`, `ck_jobs_document_type`, `ck_jobs_document_bucket`, `ck_jobs_risk_flags`, `ck_audit_action` with `JOB_REJECTED`), `app.jobs_guard()` (`PROCESSING -> REJECTED`), `app.maint_find_stalled_jobs()`, bucket index `ix_jobs_tenant_bucket_created`, and `proofpath_worker` column `UPDATE` grants.
  - Verified both `proofpath_app` and `proofpath_worker` RLS reads against Neon.
- **Extractor, Policy Gatekeeper & Worker:**
  - Added prompt `src/proofpath/worker/prompts/extract_credential_v2.md`, updated `PROMPT_VERSION = "extract_credential_v2"` in `gemini_extractor.py`, stripped `"default"` keys in `groq_extractor.py::_enforce_strict_schema()`, and added deterministic triggers for all 6 types in `fake_extractor.py`.
  - Added `src/proofpath/worker/policy_gatekeeper.py`:
    - `COURSE_CERTIFICATE` / `HACKATHON_CERTIFICATE` -> `VERIFIED_CREDENTIAL` (`AUTO_VERIFIED` when third-party & no blocking warnings, else `MANUAL_REVIEW`).
    - `INTERNSHIP_COMPLETION` -> `VERIFIED_CREDENTIAL`, **always `MANUAL_REVIEW`**, `shareable_with_recruiters=false`, deterministic `risk_flags` (`MISSING_COMPANY_NAME`, `MISSING_DURATION_OR_DATES`, `MISSING_SIGNATORY_OR_CONTACT`, `MISSING_ROLE_TITLE`, `PERSONAL_EMAIL_DOMAIN`, `NOT_THIRD_PARTY_ISSUED`, `HOLDER_NAME_*`).
    - `RESUME` -> `CAREER_PROFILE` (`CLAIMED_ONLY`, claimed skills stored separately, non-shareable).
    - `INTERNSHIP_OFFER` -> `PLACEMENT_RECORD` (`OFFER_RECORDED`, `shareable_with_recruiters=false`, `skills=[]`).
    - `OTHER` / unsupported -> `REJECTED` (`INVALID_DOCUMENT_TYPE`), immediate blob deletion via `storage.delete()`, `JOB_REJECTED` audit log, no DLQ publish.
- **API & Frontend:**
  - Exposed `document_type`, `document_bucket`, `risk_flags` (redacted to `[]` for `Role.STUDENT`, including inside `extracted_data`), and `shareable_with_recruiters`, plus optional `document_type` / `document_bucket` query filters on `/v1/jobs` and `/v1/credentials`.
  - Updated `StudentPortal.tsx` into 3 bucket tabs (**Verified Credentials**, **Career Profile (Resume)**, **Placement Records (Offers)**) plus rejection feedback banner showing deleted files.
  - Added **Manual Review** tab with highlighted `risk_flags` pills to both `AdminConsole.tsx` and `OfficerConsole.tsx`.
- **Live E2E Verification (Neon + Live Groq `openai/gpt-oss-20b`):**
  - All 5 live uploads passed on the first run: `COURSE_CERTIFICATE` (`AUTO_VERIFIED`), `INTERNSHIP_COMPLETION` (`MANUAL_REVIEW`, `["MISSING_DURATION_OR_DATES", "PERSONAL_EMAIL_DOMAIN"]` visible to admin only), `RESUME` (`CAREER_PROFILE` / `CLAIMED_ONLY`, 7 claimed skills), `INTERNSHIP_OFFER` (`PLACEMENT_RECORD` / `OFFER_RECORDED`, 0 skills), and Aadhaar-like `OTHER` (`REJECTED`, `INVALID_DOCUMENT_TYPE`, blob deleted, `JOB_REJECTED` audited).

---

## 9. Phase 2 (New Product Flow): AI Skill Verification Engine & Resume Claim-vs-Proof Gap Check

- **Migration (`migrations/versions/0003_skill_assessments.py`, applied to Neon `muddy-dew-85349874`):**
  - Created `app.skill_assessments` and `app.assessment_questions` with `ENABLE` + `FORCE ROW LEVEL SECURITY` (restrictive tenant guard, student own-row CRUD, admin/officer tenant read) and `GRANT SELECT, INSERT, UPDATE` to `proofpath_app` (`SELECT` to `proofpath_worker`).
  - Extended `app.audit_logs` CHECK constraints with `ASSESSMENT_STARTED`, `ASSESSMENT_COMPLETED`, `ASSESSMENT_INTEGRITY_FLAGGED`, and `resource_type='assessment'`.
- **Engine, Contracts & Adapters:**
  - Added pure contracts (`src/proofpath/contracts/assessments.py`), port (`src/proofpath/ports/assessment.py`), and `GroqAssessmentGenerator` + deterministic `FakeAssessmentGenerator` (`src/proofpath/adapters/groq_assessment.py`).
  - **Max 2 Groq calls per attempt:** Call 1 generates an 8-question bank (6 adaptive MCQs: 2 EASY / 2 MEDIUM / 2 HARD, 1 Spot-the-Flaw MCQ, 1 Troubleshooting challenge with rubric); Q1–Q4 are graded deterministically server-side; Call 2 grades Q5 against the rubric (`0..100` + feedback).
  - Adaptive serving: Q1=`MEDIUM` -> Q2=`HARD` (correct) / `EASY` (wrong) -> Q3 stepped ±1 capped/floored -> Q4=`SPOT_THE_FLAW` -> Q5=`TROUBLESHOOTING`; zero leakage of `correct_option_index`, `explanation`, or `rubric` before completion.
- **API & Frontend:**
  - Added `src/proofpath/services/assessments.py` and `src/proofpath/api/routers/assessments.py`: `POST /v1/assessments`, `GET /v1/assessments`, `GET /v1/assessments/summary`, `GET /v1/assessments/{assessment_id}`, `POST /v1/assessments/{assessment_id}/answer`, `GET /v1/students/me/skill-profile`, `GET /v1/students/{student_id}/skill-profile`.
  - Built `frontend/src/views/AssessmentModal.tsx` (countdown timer 60s/120s, progress `X / 5`, difficulty pill, `visibilitychange` tab-switch & paste counters, final proficiency dashboard) and integrated **"Verify Skill (AI Test)"**, separate Certificate vs. Assessed badges, and **Resume vs. Proof Gap Check** (`PROVEN`, `VERIFIED_UNASSESSED`, `NEEDS_PRACTICE`, `UNVERIFIED_CLAIM`) into `StudentPortal.tsx`, plus **Skill Readiness** tabs in `AdminConsole.tsx` and `OfficerConsole.tsx`.
- **Live E2E Verification (Neon + Live Groq `openai/gpt-oss-20b`):**
  - Resume eligibility gate returned `422`; live 5-question assessment completed (`c2cd07df-a4bb-414e-b7db-f9f96f2ff8d9`, adaptive path `["MEDIUM", "EASY", "MEDIUM"]`, `overall_proficiency=62`, `integrity_status="CLEAN"`); `GET /v1/students/me/skill-profile` returned `total=13` (`proven=1`, `needs_practice=1`, `verified_unassessed=9`, `unverified_claim=2`); `vikram`, `kabir`, and `admin@demo-b` all received `404` on Asha's assessment.

---

## 10. Phase 3A: Public Recruiter Verify Link (`/verify/:token`)

- **Migration (`migrations/versions/0004_public_share_links.py`, applied to Neon `muddy-dew-85349874`):**
  - Created `app.public_share_links` with `ENABLE` + `FORCE ROW LEVEL SECURITY`, partial unique active-link index per `(tenant_id, student_id)`, and `SHARE_LINK_CREATED`, `SHARE_LINK_REVOKED`, `PUBLIC_VERIFY_VIEWED` audit actions (`resource_type='share_link'`).
  - Added narrow `SECURITY DEFINER` function `app.public_lookup_share_link(token, request_id, ip, user_agent)` (`SET search_path = app, pg_temp`) that verifies active token/tenant/student, increments `view_count`, writes `PUBLIC_VERIFY_VIEWED`, and returns strictly `(tenant_id, student_id, include_resume_gap, student_name, college_name)`.
- **Contracts, Service & API:**
  - Added `src/proofpath/contracts/sharing.py`, `src/proofpath/services/sharing.py`, and `src/proofpath/api/routers/sharing.py`:
    - Authenticated student routes: `GET /v1/students/me/share-link`, `POST /v1/students/me/share-link` (create/update/rotate), `DELETE /v1/students/me/share-link` (immediate revoke).
    - Public unauthenticated route: `GET /v1/public/verify/{share_token}` (`404` on invalid/revoked).
  - Strictly minimized payload: exposes only shareable `VERIFIED_CREDENTIAL` items (`AUTO_VERIFIED`/`MANUALLY_VERIFIED`), separate AI proficiency + integrity status, SHA-256 hash, and optional `resume_gap`. Zero email, zero UUIDs, zero `PLACEMENT_RECORD` / `MANUAL_REVIEW` / `REJECTED` / `risk_flags` / blob URLs.
- **Frontend:**
  - Added **Recruiter Verification Link** card in `StudentPortal.tsx` (generate, copy URL, view count, toggle Resume Claim-vs-Proof table, rotate token, revoke).
  - Added standalone unauthenticated `PublicVerifyView.tsx` mounted on `/verify/:token` in `App.tsx` (no login redirect, clean revoked/404 state).
- **Live E2E Verification (Neon):**
  - Asha generated a link; unauthenticated `GET /v1/public/verify/{token}` returned `200` (`credentials=7`, `resume_gap=13`, `view_count=1`, zero private leaks); `vikram` & `kabir` could not view or revoke it; rotate invalidated old token (`404`); revoke immediately returned `404`; audit trail verified (`SHARE_LINK_CREATED`, `PUBLIC_VERIFY_VIEWED`, `SHARE_LINK_REVOKED`).

---

## 11. Idempotent Showcase Seeder (`python -m proofpath.cli seed-showcase`)

- Added `src/proofpath/showcase_seed.py` and wired `seed-showcase` in `src/proofpath/cli.py` (leaving `seed-demo` untouched and never deleting/truncating `app.audit_logs`).
- Seeds deterministic multi-tenant demo users (`rohan`, `meera`, `arjun`, `sneha` in `demo-college-a`; `priya` in `demo-college-b`), 22 jobs across all 4 buckets (`COURSE_CERTIFICATE`, `HACKATHON_CERTIFICATE`, `INTERNSHIP_COMPLETION` with `risk_flags`, `RESUME`, `INTERNSHIP_OFFER`, `REJECTED` without blob, and retryable `DEAD_LETTER`), real lightweight PDFs in `var/blobs`, 8 completed assessments (weak skills on `IAM`, `Cloud Networking`, `System Design`; 2 `FLAGGED`), active share links for Asha & Rohan, and idempotent JSONL appends.
- Leaves Asha's `PostgreSQL & Backend Engineering` cert unassessed as the live demo hook for **"Verify Skill (AI Test)"**.
- Verified double-run idempotency against Neon (`Run 2`: `0` rows inserted across users, jobs, assessments, share links, and JSONL events) and verified `proofpath_app` RLS isolation + zero private leaks on Asha's public verify payload.

---

## 12. Manual Review Decision Actions (`POST /v1/admin/jobs/{job_id}/review`)

- **Migration (`migrations/versions/0005_manual_review_actions.py`, applied to Neon `muddy-dew-85349874`):**
  - Added `'MANUALLY_VERIFIED'` to `ck_jobs_verif_level` and `'JOB_MANUALLY_APPROVED'` / `'JOB_MANUALLY_REJECTED'` to `ck_audit_action`.
  - Updated `app.jobs_guard()` to allow `('COMPLETED','REJECTED')` for manual review rejections.
  - Updated `jobs_update_platform` RLS policy to include `'placement_officer'` alongside `'admin'` and `'system'`.
  - Granted least-privilege `UPDATE (verification_level, shareable_with_recruiters) ON app.jobs TO proofpath_app`.
- **Contracts, Service & API:**
  - Added `VerificationLevel.MANUALLY_VERIFIED`, `ERROR_RETRYABLE["MANUAL_REVIEW_REJECTED"] = False`, `ManualReviewRequest`, and `ManualReviewResponse`.
  - Added `review_manual_job()` in `src/proofpath/services/jobs_query.py` and `POST /v1/admin/jobs/{job_id}/review` in `src/proofpath/api/routers/admin.py` (roles: `ADMIN`, `PLACEMENT_OFFICER`; `403` for students, `404` missing/cross-tenant, `409 JOB_NOT_IN_MANUAL_REVIEW` unless `COMPLETED` + `MANUAL_REVIEW`).
  - `APPROVE` sets `verification_level='MANUALLY_VERIFIED'` and `shareable_with_recruiters = (bucket == 'VERIFIED_CREDENTIAL')`, automatically exposing approved internships on `/verify/:token`. `REJECT` sets `status='REJECTED'`, clears `verification_level=None`, sets `shareable_with_recruiters=false`, stores reviewer note in `last_error` (`MANUAL_REVIEW_REJECTED`), and shows the reason to students.
  - Updated `list_credentials()` to prefer `job.verification_level` over `extracted_data.verification_level`. Re-exported OpenAPI / JSON Schema snapshots (`export-schemas --check` green).
- **Frontend UI:**
  - Added green **Approve** and red **Reject** (prompting for an optional short reason) buttons next to `Preview` in the **Manual Review Queue** in both `AdminConsole.tsx` and `OfficerConsole.tsx`, refreshing the queue after action.
  - Styled `MANUALLY_VERIFIED` as an emerald badge in `StudentPortal.tsx` and kept the rejection banner accurate for `MANUAL_REVIEW_REJECTED`.
- **Quality Gate Status:** `ruff check .`, `ruff format --check .` (107 files), `mypy src/proofpath` (75 files), `lint-imports` (4 kept, 0 broken), `export-schemas --check`, `pytest tests/unit` (52 passed), and `frontend` (`typecheck`, 10/10 Vitest tests, `vite build`) all passed.

---

## 13. Live Neon/Postgres Analytics Adapter (Officer Console Fix)

- **Root Cause:** `src/proofpath/api/main.py::_build_analytics_query()` returned `StubAnalyticsQueryService()` whenever `ANALYTICS_BACKEND != "bigquery"` (including local `ANALYTICS_BACKEND=jsonl`), so `/v1/analytics/shortlists`, `/v1/analytics/skill-gap`, `/v1/analytics/fairness`, and `/v1/analytics/naac-nirf-summary` always returned empty results. Existing `seed-showcase` students in Neon already had `department` and `graduation_year` populated.
- **Fix (`src/proofpath/adapters/pg_analytics.py`):**
  - Added `PostgresAnalyticsQueryService` implementing `AnalyticsQueryService` inside tenant-scoped `system_session(session_factory, tenant_id)` (preserving `FORCE ROW LEVEL SECURITY` and `import-linter` boundaries).
  - Wired `_build_analytics_query(cfg, session_factory)` in `src/proofpath/api/main.py` to return `PostgresAnalyticsQueryService` when `analytics_backend != "bigquery"`.
  - Added `DOCUMENT_TYPE` to `audit_dimension` in `ports/analytics.py`, `adapters/bq_analytics.py`, `api/routers/analytics.py`, `frontend/src/api/client.ts`, and `frontend/src/views/OfficerConsole.tsx`. Re-exported OpenAPI schema.
- **Live Verification Against Neon (`muddy-dew-85349874` via temp `uvicorn` on `:8001`):**
  - `Shortlists (Python, any)`: `200`, `5` students (`demo-college-a` only); `demo-college-b` officer saw `0` `demo-college-a` students.
  - `Skill-Gap Heatmap`: `200`, `60` cohort × skill cells (e.g. `CSE/2027/LLM Engineering`, `CRITICAL`, `0.75`).
  - `Fairness Audit`: `200`, `14` rows (`flagged_only=true` returned `2` `REVIEW` rows; `GENDER`/`SOCIAL_CATEGORY` suppressed below `n=5`).
  - `NAAC / NIRF (2026-27, ALL)`: `200`, `6` rows (`ENROLLED_STUDENTS=6`, `VERIFIED_MOOC_CERTS=16`, `VERIFIED_INTERNSHIPS=5`, `PLACEMENT_OFFERS_RECORDED=3`, `AI_ASSESSED_STUDENTS=5`, `AI_AVG_PROFICIENCY=74.9%`); CSV export `200` (`8` lines).
  - Student RBAC (`asha@demo-a.edu.in`): `403` on all 4 `/v1/analytics/*` routes.
- **Quality Gate Status:** `ruff check .`, `ruff format --check .` (109 files), `mypy src/proofpath` (76 files), `lint-imports` (4 kept, 0 broken), `export-schemas --check`, `pytest tests/unit` (56 passed), and `frontend` (`typecheck`, 10/10 Vitest, `vite build`) all passed.

---

## 14. Multi-Certificate Student Evidence Modal (`GET /v1/analytics/students/{student_id}/evidence`)

- **Backend:** Added `CertificateAssessmentBadge`, `StudentEvidenceCertificate` (no `risk_flags`, no pre-signed URLs), and `StudentEvidenceResponse` in `src/proofpath/contracts/api.py`, `student_evidence(...)` to `AnalyticsQueryService` (`ports/analytics.py`), `PostgresAnalyticsQueryService` (`adapters/pg_analytics.py`), and `BigQueryAnalyticsQueryService` / `StubAnalyticsQueryService` (`adapters/bq_analytics.py`). Exposed `GET /v1/analytics/students/{student_id}/evidence?skills=...` in `src/proofpath/api/routers/analytics.py` (`PLACEMENT_OFFICER`, `ADMIN`; `403` for students, `404` for cross-tenant/missing via Neon RLS).
  - Strictly filters `COMPLETED`, `VERIFIED_CREDENTIAL`, and `AUTO_VERIFIED` / `MANUALLY_VERIFIED` (excludes `MANUAL_REVIEW`, `PLACEMENT_RECORD`, `CAREER_PROFILE`, `REJECTED`, `DEAD_LETTER`).
  - Splits verified certificates into `matched_certificates` vs `other_certificates` (case-insensitive skill match; all under `matched_certificates` when `skills` is empty) and attaches `latest_assessment` (`overall_proficiency`, `integrity_status`, `completed_at`).
- **Frontend:** Created `frontend/src/views/StudentEvidenceModal.tsx` (header with cohort + count, `Esc`/backdrop close, highlighted matched skill chips, collapsible other verified credentials, separate Certificate vs AI Assessed badges, lazy per-card `Preview PDF` via `/v1/jobs/{job_id}/preview-url`) and wired it into `OfficerConsole.tsx` Shortlists `View Proof`.
- **Live Verification Against Neon (`muddy-dew-85349874` via temp `:8001`):** `officer@demo-a.edu.in` received `200` (`total=10`, `matched=8`, `other=2`, zero `risk_flags`/offers/resumes/`MANUAL_REVIEW`); lazy `GET /v1/jobs/{id}/preview-url` returned `200`; `asha@demo-a.edu.in` got `403`; `officer@demo-b.edu.in` got `404`.
- **Quality Gate Status:** `ruff check .`, `ruff format --check .` (109 files), `mypy src/proofpath` (76 files), `lint-imports` (4 kept, 0 broken), `export-schemas --check`, `pytest tests/unit` (57 passed), and `frontend` (`typecheck`, 11/11 Vitest, `vite build`) all passed.
