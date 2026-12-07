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
| Local Backing Services | `postgres:16-alpine` (`5432`), `gcr.io/google.com/cloudsdktool/google-cloud-cli:emulators` (`8085`), `api` (`8000`), `worker` (`8001`), `local-pusher` | Zero GCP credentials required locally (`EXTRACTOR_BACKEND=fake`, `ANALYTICS_BACKEND=jsonl`) |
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

---

## 3. Phase Completion Status & Verification Results

- **Phase 1 (Multi-Tenant OLTP Core, RLS & Async Ingestion):** **COMPLETE & VERIFIED**
- **Phase 2 (Idempotent Worker, Gemini Structured Outputs, Retries, DLQ & Replay):** **COMPLETE & VERIFIED**
- **Phases 3–5:** Intentionally not built yet.

### Phase 2 Verification Summary
- `ruff check .`: **PASS** (`All checks passed!`)
- `ruff format --check .`: **PASS** (`75 files already formatted`)
- `mypy src/proofpath`: **PASS** (`Success: no issues found in 61 source files`, strict on `contracts/`, `ports/`, `db/`)
- `lint-imports`: **PASS** (`4 kept, 0 broken`)
- `python -m proofpath.cli export-schemas --check`: **PASS** (`All contract and OpenAPI snapshots match.`, including `/v1/jobs/{job_id}/replay` and `/v1/jobs:bulk-replay`)
- `pytest -v` (live Docker `postgres:16-alpine` + Pub/Sub emulator): **33 passed, 0 failed, 0 skipped**
  - `tests/unit/` (21 tests): Phase 1 contracts/helpers/security/snapshots (15) + Phase 2 exhaustive §3.7 error classifier & scrubbing, `pypdf[crypto]` preflight (text/scanned/image/encrypted/corrupt/page-limit/truncation), V1–V18 normalization & holder-name matching, deterministic `uuid5` `VerificationEventRow` & `JsonlAnalyticsSink`, mocked `GeminiExtractor` Structured Outputs & error mapping, worker route isolation, and `LocalPusher` backoff/10-attempt native DLQ forwarding (6).
  - `tests/rls/` (5 adversarial tests): role safety, fail-closed unset context, cross-tenant/cross-student isolation, append-only `audit_logs`, `trg_jobs_guard` + column grants.
  - `tests/integration/` (7 tests): Phase 1 API & Pub/Sub emulator (4) + Phase 2 happy path (text PDF, scanned PDF, PNG, `RESUME` + JSONL export), sequential & cross-student dedup (student `canonical_job_id` redaction), `asyncio.Barrier(2)` concurrent `uq_jobs_completed_sha` race recovery, terminal redelivery idempotency, permanent/transient/native-DLQ chaos, admin single & bulk replay (`403`/`409`/`202` -> `COMPLETED`), and sweeper `UNPUBLISHED`/`LEASE_EXPIRED` recovery (3).
- **Live Docker Compose E2E (`api` -> `pubsub` -> `local-pusher` -> `worker` -> `postgres` + `./var/analytics`):** Verified end-to-end PDF upload transitioning `QUEUED -> COMPLETED` with JSONL event written, `api` returning `404` on `/internal/*`, and `worker` healthy on `:8001`.

---

## 4. Exact Commands to Start & Verify Phase 1 + Phase 2 Locally (Windows PowerShell)

```powershell
# 1. Build the unified proofpath-app image (DOCKER_BUILDKIT=0 avoids OneDrive reparse-point read errors)
$env:DOCKER_BUILDKIT = '0'
docker build -t proofpath-app:local .

# 2. Start PostgreSQL 16, Pub/Sub emulator, migrate, pubsub-init, API (:8000), Worker (:8001), and local-pusher
docker compose up -d --no-build
docker compose ps -a

# 3. Seed demo-college-a and demo-college-b (idempotent; demo password: DemoPassw0rd!2026)
docker compose exec -T `
  -e OWNER_DATABASE_URL="postgresql+psycopg://proofpath_owner:dev_owner_password_change_me@postgres:5432/proofpath" `
  api python -m proofpath.cli seed-demo

# 4. Probe live API & Worker endpoints (confirm /internal/* returns 404 on API)
Invoke-RestMethod http://localhost:8000/healthz
Invoke-RestMethod http://localhost:8000/readyz
Invoke-RestMethod http://localhost:8001/healthz
Invoke-RestMethod http://localhost:8001/readyz

# 5. Run all linters, type checks, architecture boundary checks, contract snapshots, and full test suite
.venv\Scripts\ruff.exe check .
.venv\Scripts\ruff.exe format --check .
.venv\Scripts\mypy.exe src/proofpath
.venv\Scripts\lint-imports.exe
.venv\Scripts\python.exe -m proofpath.cli export-schemas --check
.venv\Scripts\pytest.exe -v

# 6. Tear down stack and volumes when finished
docker compose down -v
```
