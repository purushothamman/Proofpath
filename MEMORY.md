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
| Local Backing Services | `postgres:16-alpine` (`5432`), `gcr.io/google.com/cloudsdktool/google-cloud-cli:emulators` (`8085`) | Zero GCP credentials required locally |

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
   - `migrate`, `pubsub-init`, and `api` share `image: proofpath-app:local` built from `Dockerfile` (which copies `ARCHITECTURE.md` because `pyproject.toml` sets `readme = "ARCHITECTURE.md"`). `.dockerignore` excludes `.venv/`, caches, and `var/`.

---

## 3. Phase 1 Completion Status & Verification Results

**Status:** **COMPLETE & VERIFIED** (Phase 1 only — Phases 2–5 intentionally not built).

### Verification Summary
- `ruff check .`: **PASS** (`All checks passed!`)
- `ruff format --check .`: **PASS** (`54 files already formatted`)
- `mypy src/proofpath`: **PASS** (`Success: no issues found in 44 source files`, strict on `contracts/`, `ports/`, `db/`)
- `lint-imports`: **PASS** (`4 kept, 0 broken` — Contracts leaf, API/Worker isolation, API router `system_session` restriction, Thin UI purity)
- `python -m proofpath.cli export-schemas --check`: **PASS** (`All contract and OpenAPI snapshots match.`)
- `pytest -v` (against live Docker `postgres:16-alpine` + Pub/Sub emulator): **24 passed, 0 failed, 0 skipped**
  - `tests/unit/` (15 tests): Pydantic v2 strict contracts & invariants, filename sanitization, magic-byte sniffing, `LocalBlobStorage`, JWT `kid` rotation, log redaction, RBAC `require_roles` route audit, `/internal/*` 404 check, banned `SET LOCAL` scan, JSON Schema & OpenAPI snapshot drift check.
  - `tests/rls/` (5 adversarial tests): runtime role safety self-check (`proofpath_app`/`proofpath_worker` pass, `proofpath_owner` rejected); unset context fail-closed (`SELECT` = 0 rows, `INSERT` fails SQLSTATE `42501`, `UPDATE` = 0 rows across all 4 tables); cross-tenant isolation across `student`, `placement_officer`, `admin` + cross-student isolation + cross-tenant `INSERT` denial; append-only `app.audit_logs` blocking `UPDATE`/`DELETE` with `42501` for `proofpath_owner`, `proofpath_app`, and `proofpath_worker`; `trg_jobs_guard` blocking `QUEUED -> COMPLETED` and immutable column updates + column-grant enforcement.
  - `tests/integration/` (4 tests): `/healthz` & `/readyz`; full `POST /v1/submissions` flow (< 300 ms local), `SubmissionEvent` v1.0 validation, `published_at` update, `PUBLISH_DEFERRED` resilience, `Idempotency-Key` replay (`202` + `Idempotent-Replayed: true`) & conflict (`409`), `403`/`413`/`415`/`422`/`429` rejections, `GET /v1/jobs`, `GET /v1/jobs/{id}` (`Retry-After: 2`, cross-tenant/cross-student `404`), signed preview URL download, `GET /v1/credentials`, `GET /v1/me` (no protected attrs), `POST /v1/auth/password` token revocation, 5-failure login lockout, admin user CRUD & safety rails (`SELF_MODIFICATION_FORBIDDEN`), policy overrides, audit logs, and real Pub/Sub emulator publish/pull verification.

---

## 4. Exact Commands to Start & Verify Phase 1 Locally (Windows PowerShell)

```powershell
# 1. Build the unified proofpath-app image (DOCKER_BUILDKIT=0 avoids OneDrive reparse-point read errors)
$env:DOCKER_BUILDKIT = '0'
docker build -t proofpath-app:local .

# 2. Start PostgreSQL 16, Pub/Sub emulator, DB bootstrap + Alembic migration, pubsub-init, and API
docker compose up -d --no-build
docker compose ps -a

# 3. Seed demo-college-a and demo-college-b (idempotent; demo password: DemoPassw0rd!2026)
docker compose exec -T `
  -e OWNER_DATABASE_URL="postgresql+psycopg://proofpath_owner:dev_owner_password_change_me@postgres:5432/proofpath" `
  api python -m proofpath.cli seed-demo

# 4. Probe live API endpoints (confirm /internal/* returns 404)
Invoke-RestMethod http://localhost:8000/healthz
Invoke-RestMethod http://localhost:8000/readyz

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
