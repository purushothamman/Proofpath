# ProofPath — Architecture & Technical Specification

| Field | Value |
|---|---|
| Document | `ARCHITECTURE.md` (normative build specification) |
| System | ProofPath — multi-tenant, event-driven credential verification & institutional placement analytics |
| Cloud | Google Cloud (primary region `asia-south1`, Mumbai) |
| Language | Python 3.12+ (API, worker, validation, dbt, UI) |
| Status | v1.0 — frozen for Phases 1–5 |
| Audience | Downstream coding agents and human reviewers |

---

## 0. Document Conventions (read first)

### 0.1 Normative language
- **MUST / MUST NOT** — mandatory. Deviation requires an amendment to this document.
- **SHOULD / SHOULD NOT** — strong default. Deviation must be recorded in the PR description.
- **MAY** — optional, at implementer's discretion.

If an implementation detail isn't specified here, implementers MUST pick the simplest option that keeps every MUST rule intact, and record the choice in [Appendix E](#appendix-e--architecture-decision-log).

### 0.2 Global conventions

| Concern | Convention |
|---|---|
| Identifiers | UUIDv4, lowercase canonical string form (`8-4-4-4-12`). `job_id` is generated **by the API** before the GCS write. Other PKs use `gen_random_uuid()`. |
| Timestamps | Stored as `timestamptz` (PostgreSQL) / `TIMESTAMP` (BigQuery) in **UTC**. Serialized as RFC 3339 with `Z` suffix (`2026-12-05T10:02:33.123Z`). |
| Business calendar | "Day" boundaries (quotas, GCS date path) use **UTC**. Academic year (`YYYY-YY`, July 1 → June 30) is computed in **`Asia/Kolkata`**. |
| Enumerations | PostgreSQL: `text` + `CHECK (col IN (...))`, **not** native `ENUM` types (easier migrations). Python: `enum.StrEnum`. Values are `UPPER_SNAKE_CASE`, except role names, which are `lower_snake_case` (`student`, `placement_officer`, `admin`). |
| Hashes | SHA-256, lowercase hex, 64 chars. |
| JSON field naming | `snake_case` everywhere (API, events, BigQuery, dbt). |
| Money / scores | `Decimal` in Python, `numeric` in PostgreSQL, `NUMERIC` in BigQuery. Never binary float for scores. Confidence values (0–1) are `float`. |
| Python package | `proofpath` (import root). Pydantic v2 only, SQLAlchemy 2.0 typed ORM (`Mapped[...]`), `psycopg` v3 driver (`postgresql+psycopg://`). |
| Dependency manager | `uv` with `pyproject.toml` + committed `uv.lock`. |
| Lint / format | Ruff (`ruff check`, `ruff format`). Line length 100. |
| API versioning | URI prefix `/v1`. Breaking changes → `/v2`. Event schema has its own `schema_version`. |

### 0.3 Glossary

| Term | Meaning |
|---|---|
| Tenant | One institution (college/university), identified by `tenant_id` (UUID) and `slug`. |
| Job | One uploaded document and its processing lifecycle (row in `app.jobs`). |
| Submission | The upload act that creates a job. |
| Canonical job | The first `COMPLETED` job for a given `(tenant_id, sha256)`. Later identical uploads point to it. |
| AUTO_VERIFIED | Machine-validated: a supported credential, required fields present, consistency checks passed, confidence ≥ tenant threshold, holder name matches the student. It **does not** mean the issuer confirmed it is authentic (see §3.6). |
| Lease | A time-bounded claim a worker holds on a `PROCESSING` job (`lease_token`, `lease_expires_at`). |
| DLQ | Dead-letter queue. The **authoritative** DLQ is `app.jobs.status = 'DEAD_LETTER'`. Pub/Sub topic `proof-submissions-dlq` is the transport and forensic channel. |
| System context | A DB transaction run by platform code (worker, sweeper, post-publish bookkeeping) with `app.actor_role = 'system'`. |

---

## 1. System Overview & Architecture Diagrams

### 1.1 Goals and non-goals

**Goals (v1)**
1. Accept uploads in **< 800 ms p95** (≤ 10 MiB) by moving all extraction off the request path (`202 Accepted`).
2. **Zero lost submissions.** Every accepted job ends in a terminal state (`COMPLETED`, `DUPLICATE_SKIPPED`, `DEAD_LETTER`), or stays visible and alertable while non-terminal.
3. **Exactly-once effect on top of at-least-once delivery.** Duplicate deliveries, client retries, and identical documents never inflate verified counts.
4. **Tenant isolation enforced by the database** (PostgreSQL RLS), not only by application `WHERE` clauses.
5. **Strict OLTP/OLAP separation.** Analytics never query Cloud SQL. Operations never depend on BigQuery being available, except the commit-then-export step described in §1.9.2.
6. Bias-audited, contract-enforced marts for shortlisting and NAAC/NIRF reporting.
7. Runs fully locally (Docker Compose) and costs about USD 12–20/month on GCP while active.

**Non-goals (v1)**
- Issuer-side authenticity checks (calling issuer APIs, QR/verification-URL crawling). Planned for later; the `verification_url` field is captured now.
- Human review workflow for `NEEDS_REVIEW` credentials (data is captured; there is no UI action yet).
- Placement outcome ingestion (offer letters). NIRF "Graduation Outcomes" placement metrics are therefore **not** produced.
- SSO/OIDC federation for end users (v1 uses email + password + JWT).
- Cross-tenant (platform super-admin) web UI. Tenant provisioning is a CLI operation.
- Real-time push (WebSocket/SSE) status. v1 uses polling.

### 1.2 Component architecture

```mermaid
flowchart LR
  subgraph CLIENTS["Clients"]
    UI["Streamlit UI - Cloud Run proofpath-ui"]
    LS["Looker Studio - optional"]
  end

  subgraph OLTP["OLTP - Operational Path"]
    API["FastAPI API - Cloud Run proofpath-api"]
    PG[("Cloud SQL PostgreSQL 16 - RLS enforced")]
    GCS[("GCS raw artifacts bucket")]
    TOPIC{{"Pub/Sub topic proof-submissions"}}
    SUB["Push subscription proof-submissions-worker-push"]
    WRK["FastAPI Worker - Cloud Run proofpath-worker"]
    GEM["Gemini via google-genai - Structured Outputs"]
    DLQ{{"Pub/Sub topic proof-submissions-dlq"}}
    DLQR["Push subscription proof-submissions-dlq-reconciler"]
    DLQA["Pull subscription proof-submissions-dlq-archive"]
    SM["Secret Manager"]
  end

  subgraph OLAP["OLAP - Analytical Path"]
    BQRAW[("BigQuery dataset raw")]
    DBT["dbt Core - Cloud Run Job proofpath-dbt"]
    BQSTG[("BigQuery staging and intermediate")]
    BQM[("BigQuery marts")]
  end

  SCHED["Cloud Scheduler"]

  UI -->|"HTTPS + Bearer JWT"| API
  API -->|"SQL, SET LOCAL tenant context"| PG
  API -->|"PUT raw object, signed URLs"| GCS
  API -->|"publish SubmissionEvent v1.0"| TOPIC
  API -->|"parameterized, tenant-scoped queries"| BQM
  TOPIC --> SUB
  SUB -->|"OIDC-authenticated push"| WRK
  WRK --> PG
  WRK -->|"GET raw object"| GCS
  WRK --> GEM
  WRK -->|"insertAll with insertId"| BQRAW
  WRK -->|"permanent failure: DeadLetterEvent"| DLQ
  SUB -.->|"native dead-lettering after 10 deliveries"| DLQ
  DLQ --> DLQR
  DLQ --> DLQA
  DLQR -->|"OIDC push"| WRK
  SCHED -->|"sweep, profile export"| WRK
  SCHED -->|"hourly dbt build"| DBT
  BQRAW --> DBT
  DBT --> BQSTG
  DBT --> BQM
  LS -->|"viewer credentials + row access policies"| BQM
  SM -.-> API
  SM -.-> WRK
```

### 1.3 Deployable units

All Python services ship from **one container image** (`proofpath-app`), selected by `PROOFPATH_SERVICE`. dbt ships as a second image (`proofpath-dbt`).

| Unit | Type | Entrypoint | Public? | Purpose |
|---|---|---|---|---|
| `proofpath-api` | Cloud Run service | `PROOFPATH_SERVICE=api` → `uvicorn proofpath.api.main:app` | Yes (app-level JWT auth) | `/v1/*` REST API, health probes |
| `proofpath-worker` | Cloud Run service | `PROOFPATH_SERVICE=worker` → `uvicorn proofpath.worker.main:app` | No (Cloud Run IAM; invoker = Pub/Sub push SA and Scheduler SA) | `/internal/*` endpoints: consume, DLQ reconcile, sweep, exports |
| `proofpath-ui` | Cloud Run service | `PROOFPATH_SERVICE=ui` → `streamlit run proofpath/ui/app.py` | Yes | Thin role-based demo/ops UI |
| `proofpath-migrate` | Cloud Run job | `python -m proofpath.cli db-bootstrap && alembic upgrade head` | No | Creates DB roles and runs migrations |
| `proofpath-dbt` | Cloud Run job | `dbt build --target prod` | No | Medallion transformations and tests |

> [!IMPORTANT]
> `/internal/*` routes MUST be mounted only when `PROOFPATH_SERVICE=worker`. The public API image path MUST return `404` for any `/internal/*` request.

### 1.4 Ingestion sequence (`POST /v1/submissions`)

```mermaid
sequenceDiagram
  autonumber
  actor ST as Student via Streamlit
  participant API as proofpath-api
  participant PG as Cloud SQL
  participant GCS as GCS raw bucket
  participant PS as Pub/Sub proof-submissions
  ST->>API: POST /v1/submissions multipart, Bearer JWT, Idempotency-Key
  API->>API: Verify JWT signature, exp, aud, iss, role is student
  API->>PG: Txn A with tenant context - user active, token_version, tenant ACTIVE, policy, daily quota
  API->>API: Stream file in 1 MiB chunks - size cap, sha256, magic-byte sniff
  API->>PG: Txn B - idempotency lookup (only if key supplied)
  API->>GCS: Upload object with ifGenerationMatch=0
  API->>PG: Txn C - INSERT job QUEUED and audit SUBMISSION_CREATED, COMMIT
  API->>PS: Publish SubmissionEvent v1.0 (10 s timeout)
  API->>PG: Txn D system context - SET published_at
  API-->>ST: 202 Accepted with job_id, status_url, Location header
```

### 1.5 Worker processing sequence with retry and DLQ loop

```mermaid
sequenceDiagram
  autonumber
  participant PS as Pub/Sub push subscription
  participant W as proofpath-worker
  participant PG as Cloud SQL
  participant GCS as GCS
  participant G as Gemini
  participant BQ as BigQuery raw
  participant DLQ as proof-submissions-dlq
  PS->>W: POST /internal/worker/consume (OIDC, envelope, deliveryAttempt)
  W->>W: Validate envelope and SubmissionEvent v1.0
  W->>PG: Txn T1 system context - SELECT job FOR UPDATE NOWAIT
  alt Job already terminal
    W->>BQ: Re-export terminal event if analytics_exported_at is null
    W-->>PS: 200 ack
  else Completed job with same tenant_id and sha256 exists
    W->>PG: Status DUPLICATE_SKIPPED, canonical_job_id, audit, COMMIT
    W->>BQ: insertAll JOB terminal event
    W-->>PS: 200 ack
  else Claimable
    W->>PG: Status PROCESSING, attempt_count + 1, new lease, audit, COMMIT
    W->>GCS: Download bytes, verify sha256
    W->>W: pypdf preflight and text extraction
    W->>G: generate_content with response_schema
    alt Valid extraction
      W->>PG: Txn T2 - COMPLETED and extracted_data guarded by lease_token, audit, COMMIT
      W->>BQ: insertAll terminal event (insertId = event_id)
      W->>PG: Txn T3 - SET analytics_exported_at
      W-->>PS: 200 ack
    else Transient error and attempts below cap
      W->>PG: Status back to QUEUED, error_code, last_error, COMMIT
      W-->>PS: 503 nack - Pub/Sub exponential backoff
    else Permanent error or attempt cap reached
      W->>DLQ: Publish DeadLetterEvent
      W->>PG: Status DEAD_LETTER, error_code, last_error, audit, COMMIT
      W->>BQ: insertAll terminal event
      W-->>PS: 200 ack - healthy traffic is not blocked
    end
  end
  Note over PS,DLQ: If the worker cannot respond 2xx in 10 deliveries, Pub/Sub forwards the original message to the DLQ topic.
  DLQ->>W: POST /internal/worker/dlq via dlq-reconciler subscription
  W->>PG: Mark DEAD_LETTER (DELIVERY_ATTEMPTS_EXHAUSTED) if not terminal
```

### 1.6 Job state machine

```mermaid
stateDiagram-v2
  [*] --> QUEUED: submission accepted
  QUEUED --> PROCESSING: worker claim, attempt_count incremented
  QUEUED --> DUPLICATE_SKIPPED: completed job with same sha256 exists
  QUEUED --> DEAD_LETTER: cap reached, native DLQ, or pre-claim permanent error
  PROCESSING --> COMPLETED: valid extraction committed
  PROCESSING --> DUPLICATE_SKIPPED: unique index race lost
  PROCESSING --> QUEUED: transient error, attempts remain
  PROCESSING --> DEAD_LETTER: permanent error or attempt cap reached
  PROCESSING --> PROCESSING: expired lease reclaimed
  DEAD_LETTER --> QUEUED: admin replay
  COMPLETED --> [*]
  DUPLICATE_SKIPPED --> [*]
```

**Allowed transitions.** This set is exhaustive. It is enforced by trigger `app.jobs_guard` (§2.6) and must also be enforced in the Python domain layer.

| From | To | Actor | Guard |
|---|---|---|---|
| `QUEUED` | `PROCESSING` | worker | Row lock held; `attempt_count < WORKER_MAX_ATTEMPTS`; no `COMPLETED` duplicate |
| `QUEUED` | `DUPLICATE_SKIPPED` | worker | `COMPLETED` job with same `(tenant_id, sha256)` exists |
| `QUEUED` | `DEAD_LETTER` | worker / DLQ reconciler | `attempt_count >= WORKER_MAX_ATTEMPTS` at claim time, or event/job integrity failure, or native DLQ delivery |
| `PROCESSING` | `COMPLETED` | worker | `lease_token` matches; partial unique index not violated |
| `PROCESSING` | `DUPLICATE_SKIPPED` | worker | `COMPLETED` insert lost the race on `uq_jobs_completed_sha` |
| `PROCESSING` | `QUEUED` | worker | Transient error and `attempt_count < WORKER_MAX_ATTEMPTS` |
| `PROCESSING` | `DEAD_LETTER` | worker / DLQ reconciler | Permanent error, or transient error with `attempt_count >= WORKER_MAX_ATTEMPTS`, or native DLQ delivery with expired lease |
| `PROCESSING` | `PROCESSING` | worker | Old lease expired (`lease_expires_at < now()`); new `lease_token` |
| `DEAD_LETTER` | `QUEUED` | admin (replay) | `replay_count < policy.max_replays_per_job`; raw artifact exists |

Terminal states: `COMPLETED` and `DUPLICATE_SKIPPED` (absorbing). `DEAD_LETTER` is terminal except for admin replay.

### 1.7 OLAP pipeline

```mermaid
flowchart LR
  W["Worker terminal transition"] -->|"insertAll, insertId = event_id"| RAW1[("raw.verification_events - partitioned by DATE(event_ts)")]
  EXP["Worker /internal/exports/student-profiles every 6h"] -->|"load job, WRITE_TRUNCATE partition"| RAW2[("raw.student_profile_snapshots")]
  EXP -->|"load job, WRITE_TRUNCATE"| RAW3[("raw.tenant_snapshots")]
  SEEDS["dbt seeds: skill_aliases, skill_taxonomy, skill_demand"] --> INT
  RAW1 --> STG["staging: stg_verification_events (incremental merge, dedup on event_id)"]
  RAW2 --> STG2["staging: stg_student_profiles (latest snapshot)"]
  RAW3 --> STG3["staging: stg_tenants"]
  STG --> INT["intermediate: job terminal state, credential entity resolution, skill normalization, cohort enrichment"]
  STG2 --> INT
  STG3 --> INT
  INT --> M1["marts.mart_verified_shortlists"]
  INT --> M2["marts.mart_skill_gap_heatmap"]
  INT --> M3["marts.mart_fairness_audit"]
  INT --> M4["marts.mart_naac_nirf_summary"]
  INT --> M5["marts.dim_skills"]
  M1 --> APIQ["proofpath-api /v1/analytics/*"]
  M2 --> APIQ
  M3 --> APIQ
  M4 --> APIQ
  M5 --> APIQ
  M1 --> LSQ["Looker Studio"]
  M2 --> LSQ
  M3 --> LSQ
  M4 --> LSQ
```

Freshness SLA: marts are at most **75 minutes** stale (hourly `dbt build` plus run time). Every analytics API response includes `data_freshness`.

### 1.8 Thin frontend (Streamlit)

```mermaid
flowchart TD
  LOGIN["Login screen: tenant slug, email, password"] -->|"POST /v1/auth/token"| ROUTER{"role claim"}
  ROUTER -->|student| S["Student Portal"]
  ROUTER -->|placement_officer| O["Placement Officer Console"]
  ROUTER -->|admin| A["Admin Ops Console"]
  S --> S1["Upload: POST /v1/submissions"]
  S --> S2["Live status table: GET /v1/jobs polled every 3 s"]
  S --> S3["My credentials: GET /v1/credentials"]
  O --> O1["Shortlist search: GET /v1/analytics/shortlists"]
  O --> O2["Skill-gap heatmap: GET /v1/analytics/skill-gap"]
  O --> O3["Fairness flags: GET /v1/analytics/fairness"]
  O --> O4["Proof preview: GET /v1/jobs/id/preview-url"]
  O --> O5["NAAC/NIRF CSV: GET /v1/analytics/naac-nirf-summary?format=csv"]
  A --> A1["Dead letters: GET /v1/jobs?status=DEAD_LETTER"]
  A --> A2["Replay: POST /v1/jobs/id/replay and POST /v1/jobs:bulk-replay"]
  A --> A3["Audit trail: GET /v1/admin/audit-logs"]
  A --> A4["Users and policy: /v1/admin/users, /v1/admin/policy"]
```

UI rules:
- Streamlit is a **pure API client**. It MUST NOT hold DB, GCS, Pub/Sub, or BigQuery credentials. Its service account has no data-plane roles.
- The JWT lives only in server-side `st.session_state`. Never put it in URLs, query params, or browser storage.
- Polling uses `st.fragment(run_every=3)` and stops when every visible job is terminal.
- A role-based screen is chosen from the `role` field of `GET /v1/me`, not from client-side decoding of the JWT.

### 1.9 Runtime flow specifications

#### 1.9.1 Ingestion algorithm (`POST /v1/submissions`)

| Step | Action | Failure → response |
|---|---|---|
| ING-1 | Parse `Authorization: Bearer <jwt>`. Verify per §4.2. | `401 AUTH_TOKEN_INVALID` / `AUTH_TOKEN_EXPIRED` |
| ING-2 | Require `role == "student"`. | `403 FORBIDDEN_ROLE` |
| ING-3 | **Txn A** (tenant context, §2.4). Load user: must exist, `is_active`, `token_version == tv` claim. Load tenant: `status == 'ACTIVE'`. Resolve `TenantPolicy` (§3.5) by merging `tenants.policy` over defaults. Count the student's jobs with `created_at >= date_trunc('day', now() AT TIME ZONE 'UTC')`. | `401 AUTH_TOKEN_INVALID`; `403 TENANT_INACTIVE`; `429 QUOTA_EXCEEDED` (with `Retry-After` = seconds to next UTC midnight) |
| ING-4 | If `Content-Length` > `policy.max_file_size_bytes + 65536`, reject before reading the body. Validate `Idempotency-Key` against `^[A-Za-z0-9_-]{8,128}$` if present. | `413 FILE_TOO_LARGE`; `422 VALIDATION_ERROR` |
| ING-5 | Form fields: `file` (required), `document_type_hint` (optional `CredentialType`). | `422 VALIDATION_ERROR` |
| ING-6 | Extension = lowercase suffix of the original filename. It MUST be in the map `{pdf: application/pdf, png: image/png, jpg: image/jpeg, jpeg: image/jpeg}` **and** its MIME type MUST be in `policy.allowed_mime_types`. The client-supplied `Content-Type` is ignored. | `415 UNSUPPORTED_FILE_TYPE` |
| ING-7 | Read the upload stream in 1 MiB chunks. Update `hashlib.sha256` and the byte count. Abort as soon as the count exceeds `policy.max_file_size_bytes`. Sniff magic bytes on the first chunk: PDF `25 50 44 46 2D` (`%PDF-`), PNG `89 50 4E 47 0D 0A 1A 0A`, JPEG `FF D8 FF`. Magic bytes MUST match the extension's MIME type. | `413 FILE_TOO_LARGE`; `422 FILE_EMPTY` (0 bytes); `415 FILE_TYPE_MISMATCH` |
| ING-8 | If `Idempotency-Key` is present, **Txn B**: look up `(tenant_id, submitted_by, client_idempotency_key)`. Same `sha256` → return the original job's 202 body with header `Idempotent-Replayed: true` and stop. Different `sha256` → conflict. | `409 IDEMPOTENCY_KEY_CONFLICT` |
| ING-9 | `job_id = uuid4()`. `safe_filename = sanitize(original_filename)` (§1.9.7). Object key `{tenant_id}/{YYYY}/{MM}/{DD}/{job_id}_{safe_filename}` (UTC date). Upload with `if_generation_match=0`, `content_type=<sniffed mime>`, and metadata `tenant-id`, `job-id`, `sha256`, `uploaded-by`. | `503 STORAGE_UNAVAILABLE` |
| ING-10 | **Txn C**: `INSERT` job (`status='QUEUED'`, `attempt_count=0`, `replay_count=0`, `request_id`) **and** `INSERT` audit `SUBMISSION_CREATED` in the same transaction. On unique violation of `uq_jobs_idempotency`: roll back, delete the object (best effort), re-run ING-8. On any other DB error: delete the object (best effort). | `503 DATABASE_UNAVAILABLE` |
| ING-11 | Publish `SubmissionEvent` (`event_type="submission.created"`) with a 10 s timeout. On success, **Txn D** (system context): `UPDATE app.jobs SET published_at = now() WHERE job_id = :id AND published_at IS NULL`. On publish failure, log `PUBLISH_DEFERRED` at WARNING and **still return 202**. The sweeper (§1.9.5) republishes within ≤ 7 minutes. | — |
| ING-12 | Respond `202 Accepted`, `Location: /v1/jobs/{job_id}`, body per §4.5.1. | — |

> [!NOTE]
> Why commit before publish: if the event were published before the row committed, a fast worker could receive it and find no job (`JOB_NOT_FOUND`). With commit-first plus the `published_at` sweeper (a lightweight "outbox on the jobs table"), no event refers to a job that doesn't exist, and no committed job is left without an event.

#### 1.9.2 Worker consume algorithm (`POST /internal/worker/consume`)

Constants (config, §Appendix B): `WORKER_MAX_ATTEMPTS=5`, `WORKER_LEASE_SECONDS=360`, `WORKER_PROCESSING_BUDGET_SECONDS=240`, `GEMINI_TIMEOUT_SECONDS=60`, `GEMINI_MAX_CONCURRENCY=4` (per instance).

**Response semantics (Pub/Sub push):** `200` = ack. `503` = nack, so Pub/Sub retries with the subscription's exponential backoff (10 s → 600 s). The worker MUST NOT return any other 4xx/5xx intentionally. Unhandled exceptions are caught by a top-level handler that applies the transient path (W-F1).

| Step | Action |
|---|---|
| W-0 | Parse body as `PubSubPushEnvelope` (§3.3). Require `envelope.subscription == EXPECTED_PUSH_SUBSCRIPTION`; otherwise log `SECURITY_UNEXPECTED_SUBSCRIPTION` and return `503`. Base64-decode `message.data` and parse with `SubmissionEvent.model_validate_json`. On failure: publish `DeadLetterEvent(error_code="EVENT_SCHEMA_INVALID", raw_payload_b64=..., original_event=None)` to the DLQ topic and return `200`. If the DLQ publish fails, return `503`. |
| W-1 | **Txn T1** (tenant context = `event.tenant_id`, role `system`): `SELECT ... FROM app.jobs WHERE job_id = :job_id FOR UPDATE NOWAIT`. On `lock_not_available` (SQLSTATE `55P03`): return `503`. No row → DLQ `JOB_NOT_FOUND` (cannot mark a job), return `200`. Also load the submitter's `full_name` (for holder-name matching). |
| W-2 | Integrity: `job.sha256 == event.sha256`, `job.raw_object_uri == event.raw_object_uri`, `job.submitted_by == event.student_id`. Mismatch → permanent `EVENT_JOB_MISMATCH` → W-P. |
| W-3 | If `job.status ∈ {COMPLETED, DUPLICATE_SKIPPED, DEAD_LETTER}`: commit T1. If `analytics_exported_at IS NULL`, run W-6 (export). Return `200` (or `503` if the export failed). |
| W-4 | If `job.status == PROCESSING` and `lease_expires_at > now()`: commit and return `503` (another delivery holds the lease). |
| W-5a | If `job.attempt_count >= WORKER_MAX_ATTEMPTS`: permanent `MAX_ATTEMPTS_EXCEEDED` → W-P (from `QUEUED` or expired `PROCESSING`). |
| W-5b | **Dedup:** `SELECT job_id, submitted_by FROM app.jobs WHERE tenant_id = :t AND sha256 = :s AND status = 'COMPLETED' AND job_id <> :id LIMIT 1` (served by `uq_jobs_completed_sha`). If found: `UPDATE` to `DUPLICATE_SKIPPED`, set `canonical_job_id`, set `is_cross_student_duplicate = (canonical.submitted_by <> job.submitted_by)`, `terminal_at = now()`, clear the lease. Insert audit `JOB_DUPLICATE_SKIPPED`. Commit. Run W-6 and return `200`. |
| W-5c | **Claim:** `UPDATE` with `status='PROCESSING'`, `attempt_count = attempt_count + 1`, `lease_token = uuid4()`, `lease_expires_at = now() + WORKER_LEASE_SECONDS`, `processing_started_at = COALESCE(processing_started_at, now())`. Insert audit `JOB_PROCESSING_STARTED` (`details.attempt`). Commit T1. **No DB transaction is held during W-5d.** |
| W-5d | **Extraction** (under the per-instance `asyncio.Semaphore(GEMINI_MAX_CONCURRENCY)`, total deadline `WORKER_PROCESSING_BUDGET_SECONDS`): (1) download bytes; missing → `ARTIFACT_NOT_FOUND`. (2) Recompute sha256; mismatch → `ARTIFACT_INTEGRITY_MISMATCH`. (3) Preflight (§1.9.6). (4) Gemini call (§3.4). (5) Build `ExtractedCredential` and apply validation rules V1–V18 (§3.6). Each failure raises a typed `ProofPathError(code)`, classified per §3.7. |
| W-5e | **Txn T2**: `UPDATE app.jobs SET status='COMPLETED', extracted_data=..., verification_level=..., extraction_method=..., llm_model=..., prompt_version=..., llm_input_tokens=..., llm_output_tokens=..., page_count=..., error_code=NULL, error_retryable=NULL, last_error=NULL, lease_token=NULL, lease_expires_at=NULL, terminal_at=now() WHERE job_id=:id AND status='PROCESSING' AND lease_token=:token`. **0 rows** → lease lost: log `LEASE_LOST`, return `200` (the other delivery owns the job). **UniqueViolation on `uq_jobs_completed_sha`** → roll back, then in a new transaction find the canonical job and transition to `DUPLICATE_SKIPPED` (guarded by `lease_token`). Insert audit `JOB_COMPLETED` (details: `verification_level`, `credential_type`, `skill_count`). Commit. |
| W-6 | **Analytics export**: build the `VerificationEventRow` (§5.2), call `insert_rows_json(table, [row], row_ids=[event_id])`. On success, **Txn T3** (system context): `SET analytics_exported_at = now()`. If T3 fails, it is fine: the sweeper re-exports and staging deduplicates on `event_id`. On BigQuery failure, log `ANALYTICS_EXPORT_FAILED` and return `503`. The redelivery takes the W-3 branch and retries only the export. |
| W-7 | Return `200`. |
| W-F1 | **Transient failure** (retryable per §3.7). If `attempt_count < WORKER_MAX_ATTEMPTS`: `UPDATE` (guarded by `lease_token`) `status='QUEUED'`, clear the lease, set `error_code`, `error_retryable=true`, `last_error` (truncated to 2000 chars, secrets scrubbed). Insert audit `JOB_RETRY_SCHEDULED`. Return `503`. Otherwise go to W-P, keeping the underlying `error_code` and `error_retryable=true` (this means "retries exhausted"). |
| W-P | **Permanent failure.** (1) Publish `DeadLetterEvent` to `proof-submissions-dlq` with attribute `event_type=submission.dead_lettered`; if that fails, return `503` and revert to `QUEUED` as in W-F1, but without consuming an extra attempt. (2) `UPDATE` (guarded by `lease_token` if `PROCESSING`, else `status='QUEUED'`) `status='DEAD_LETTER'`, `error_code`, `error_retryable`, `last_error`, `terminal_at=now()`, clear the lease. Insert audit `JOB_DEAD_LETTERED`. Commit. (3) W-6. (4) Return `200` (or `503` if only the export failed). |

**Bounded concurrency** is enforced at three layers:
1. Cloud Run `containerConcurrency=4` with `max_instances=3` caps in-flight deliveries at 12.
2. The per-instance semaphore caps Gemini calls at `GEMINI_MAX_CONCURRENCY`.
3. Pub/Sub push flow control slows delivery automatically when the worker returns `503` or `429`.

#### 1.9.3 DLQ reconciler (`POST /internal/worker/dlq`)

The DLQ topic carries two message shapes:

| Shape | Origin | Attributes |
|---|---|---|
| `DeadLetterEvent` | Worker W-P / W-0 | `event_type=submission.dead_lettered` |
| Original `SubmissionEvent` | Pub/Sub native dead-lettering | Original attributes plus Pub/Sub-added `CloudPubSubDeadLetterSourceDeliveryCount`, `CloudPubSubDeadLetterSourceSubscription` |

Algorithm:
1. Require `envelope.subscription == EXPECTED_DLQ_SUBSCRIPTION`.
2. `DeadLetterEvent` with `job_id`: in a system-context transaction, lock the job. If the job is non-terminal and not under an active lease, set `DEAD_LETTER` with the event's `error_code`. Ack `200`. Without `job_id` (unparseable payload): emit structured log `DLQ_ORPHAN_MESSAGE` (counted by metric `proofpath/dlq_orphan_messages`, §6.8), ack `200`.
3. Native-forwarded `SubmissionEvent`: lock the job (`FOR UPDATE NOWAIT`; lock busy → `503`).
   - Terminal → ack `200`.
   - `PROCESSING` with active lease → `503`.
   - Else → `DEAD_LETTER` with `error_code='DELIVERY_ATTEMPTS_EXHAUSTED'`, `error_retryable=true`, `last_error = "native DLQ after N deliveries; last error: <previous error_code>"`. Audit `JOB_DEAD_LETTERED` (`details.source="PUBSUB_NATIVE"`). Export (W-6). Ack `200`.
4. The `proof-submissions-dlq-reconciler` subscription has **no** dead-letter policy. It retries for up to 7 days of retention.

#### 1.9.4 Replay (`POST /v1/jobs/{job_id}/replay`, `POST /v1/jobs:bulk-replay`)

| Step | Action |
|---|---|
| RPL-1 | Role MUST be `admin` → else `403 FORBIDDEN_ROLE`. |
| RPL-2 | Txn (tenant context): `SELECT ... FOR UPDATE` the job. Not visible → `404 NOT_FOUND`. |
| RPL-3 | `status != 'DEAD_LETTER'` → `409 JOB_NOT_REPLAYABLE` (`details.current_status`). Two concurrent replay clicks serialize on the row lock, so the second one gets 409. |
| RPL-4 | `replay_count >= policy.max_replays_per_job` → `409 REPLAY_LIMIT_EXCEEDED`. |
| RPL-5 | `storage.exists(raw_object_uri)` is false → `409 ARTIFACT_UNAVAILABLE`. |
| RPL-6 | `UPDATE`: `status='QUEUED'`, `replay_count = replay_count + 1`, `attempt_count = 0`, `error_code/error_retryable/last_error = NULL`, `terminal_at = NULL`, `published_at = NULL`, `analytics_exported_at = NULL`. Insert audit `JOB_REPLAY_REQUESTED` with `details = {reason, previous_error_code, previous_attempt_count, replay_count}`. Commit. |
| RPL-7 | Publish `SubmissionEvent` (`event_type="submission.replayed"`, new `event_id`, updated `replay_count`). On success, set `published_at`. On failure, still respond (the sweeper covers it). |
| RPL-8 | `202 Accepted` with the body in §4.5.6. |

Replay doesn't delete history. The previous `DEAD_LETTER` analytics event stays in BigQuery (its `event_id` includes the old `replay_count`). Staging and intermediate take the **latest** terminal state per job.

#### 1.9.5 Maintenance sweeper (`POST /internal/maintenance/sweep`, Cloud Scheduler every 5 min)

The sweeper calls `app.maint_find_stalled_jobs(500)` (SECURITY DEFINER, returns identifiers only). For each row, it opens a system-context transaction for that row's tenant:

| Reason | Selection predicate | Action |
|---|---|---|
| `UNPUBLISHED` | `status='QUEUED' AND published_at IS NULL AND created_at < now() - interval '2 minutes'` | Publish `SubmissionEvent(event_type="submission.republished")`; set `published_at`; audit `JOB_REPUBLISHED` |
| `STUCK_QUEUED` | `status='QUEUED' AND published_at < now() - interval '60 minutes' AND updated_at < now() - interval '60 minutes'` | Republish (idempotent); audit `JOB_REPUBLISHED` |
| `LEASE_EXPIRED` | `status='PROCESSING' AND lease_expires_at < now() - interval '5 minutes'` | Republish (the next delivery reclaims the lease); audit `JOB_REPUBLISHED` |
| `ANALYTICS_UNEXPORTED` | `status IN ('COMPLETED','DUPLICATE_SKIPPED','DEAD_LETTER') AND analytics_exported_at IS NULL AND updated_at < now() - interval '5 minutes'` | Run W-6 export |

The sweeper is safe to run concurrently and repeatedly because every downstream step is idempotent. It returns `200` with counts per reason.

#### 1.9.6 Document preflight and extraction mode (worker)

| Input | Rule | Outcome |
|---|---|---|
| PDF | `pypdf.PdfReader(BytesIO(data), strict=False)` raises `PdfReadError`/`PdfStreamError`/other parse error | Permanent `PDF_CORRUPT` |
| PDF | `reader.is_encrypted` and `reader.decrypt("")` returns `0` (`PasswordType.NOT_DECRYPTED`) | Permanent `PDF_ENCRYPTED` |
| PDF | `len(reader.pages) > policy.max_pdf_pages` | Permanent `PDF_TOO_MANY_PAGES` |
| PDF | Concatenated `page.extract_text()` (stop at `PDF_TEXT_MAX_CHARS=50000`, add warning `TEXT_TRUNCATED`) has `len(strip()) >= PDF_TEXT_MIN_CHARS=200` | `extraction_method = PDF_TEXT`: send text only |
| PDF | Extracted text is below the threshold (scanned PDF) | `extraction_method = MULTIMODAL`: send PDF bytes as `Part.from_bytes(mime_type="application/pdf")` |
| PNG/JPEG | Always | `extraction_method = MULTIMODAL`: send image bytes |

`pypdf` MUST be installed with the `crypto` extra (`pypdf[crypto]`) so AES-encrypted PDFs with empty user passwords can be opened.

#### 1.9.7 Filename sanitization (`safe_filename`)
1. Take the basename only (strip any `/` or `\` path components).
2. Unicode NFKD normalize, then drop non-ASCII characters.
3. Replace every character not in `[A-Za-z0-9._-]` with `_`. Collapse runs of `_`. Strip leading `.` and `_`.
4. Lowercase the extension. Truncate the stem so the total length is ≤ 100. If the stem is empty, use `document`.
5. `original_filename` (≤ 255 chars, as uploaded) is stored for display only and never used in paths.

### 1.10 Local development topology

`docker compose up` MUST bring up a fully working system with **no GCP credentials** (using `EXTRACTOR_BACKEND=fake`).

| Compose service | Image | Port | Notes |
|---|---|---|---|
| `postgres` | `postgres:16-alpine` | 5432 | Init script creates DB `proofpath` and roles (§2.2) |
| `pubsub` | `gcr.io/google.com/cloudsdktool/google-cloud-cli:emulators` running `gcloud beta emulators pubsub start --host-port=0.0.0.0:8085` | 8085 | The emulator doesn't implement dead-letter/retry policies, so `local-pusher` simulates them |
| `pubsub-init` | `proofpath-app` | — | Creates topics and pull subscriptions in the emulator (`python -m proofpath.cli pubsub-init`) |
| `api` | `proofpath-app` (`PROOFPATH_SERVICE=api`) | 8000 | `STORAGE_BACKEND=local`, `MESSAGING_BACKEND=pubsub` (with `PUBSUB_EMULATOR_HOST`) |
| `worker` | `proofpath-app` (`PROOFPATH_SERVICE=worker`) | 8001 | Shares the `./var/blobs` volume with `api`. `ANALYTICS_BACKEND=jsonl` |
| `local-pusher` | `proofpath-app` (`python -m proofpath.devtools.local_pusher`) | — | Pulls from emulator subscriptions and POSTs real Pub/Sub push envelopes (with `deliveryAttempt`) to the worker. On non-2xx it nacks with exponential backoff (1 s → 30 s). After 10 deliveries it forwards to the DLQ topic with the `CloudPubSubDeadLetterSourceDeliveryCount` attribute. |
| `ui` | `proofpath-app` (`PROOFPATH_SERVICE=ui`) | 8501 | `UI_API_BASE_URL=http://api:8000` |

**Port interfaces.** These are clean seams. Production and local implementations MUST pass the same contract tests.

| Port (Protocol in `proofpath/ports/`) | Methods | Implementations |
|---|---|---|
| `BlobStorage` | `put(key, fileobj, content_type, metadata) -> uri`, `open_bytes(uri) -> bytes`, `exists(uri) -> bool`, `delete(uri) -> None`, `signed_get_url(uri, ttl_seconds, filename) -> str` | `GcsBlobStorage` (`gs://`), `LocalBlobStorage` (`file://`, HMAC-signed URL served by `GET /v1/dev/blobs/{key}`, mounted only when `ENVIRONMENT=local`) |
| `EventPublisher` | `publish(topic, payload: BaseModel, attributes: dict[str,str], timeout_s) -> message_id` | `PubSubPublisher` (works against the emulator via `PUBSUB_EMULATOR_HOST`), `InMemoryPublisher` (unit tests) |
| `AnalyticsSink` | `insert_verification_event(row) -> None`, `load_profile_snapshot(rows, snapshot_date) -> None`, `load_tenant_snapshot(rows) -> None` | `BigQueryAnalyticsSink`, `JsonlAnalyticsSink` (`./var/analytics/*.jsonl`), `NullAnalyticsSink` |
| `CredentialExtractor` | `extract(doc: PreparedDocument, context: ExtractionContext) -> ExtractionResult` | `GeminiExtractor`, `FakeExtractor` (deterministic, driven by fixture filenames such as `*__transient429.pdf`, `*__notcredential.pdf` for chaos tests) |
| `AnalyticsQueryService` | `shortlists(...)`, `skill_gap(...)`, `fairness(...)`, `naac_nirf(...)` | `BigQueryAnalyticsQueryService`, `StubAnalyticsQueryService` (fixtures, local) |

Local dbt development targets a personal BigQuery dev dataset (`dbt_<user>_*`). The JSONL from `JsonlAnalyticsSink` is loaded there with `python -m proofpath.cli bq-load-local`.


---

## 2. PostgreSQL 16 Schema & RLS Policies

### 2.1 Design rules
1. All application objects live in schema **`app`**. The `public` schema is not used, and `CREATE` on `public` is revoked from `PUBLIC`.
2. **Ownership vs. runtime.** All objects are owned by `proofpath_owner`, which is used only by migrations and the provisioning CLI. Runtime services connect as `proofpath_app` (API) or `proofpath_worker` (worker). Both are `NOSUPERUSER NOBYPASSRLS`, are not table owners, and MUST NOT be members of `proofpath_owner` (membership would let them bypass RLS as owner) or `cloudsqlsuperuser`.
3. RLS is `ENABLE`d (not `FORCE`d) on every tenant-scoped table. Owner-level bypass is intentional: it lets narrowly scoped `SECURITY DEFINER` functions (§2.7) perform cross-tenant lookups (login, sweeper) without giving any runtime role `BYPASSRLS`.
4. Every tenant-scoped table has one **`RESTRICTIVE` tenant guard policy** (ANDed with all others) plus **permissive role policies**. A future permissive policy therefore can never widen access across tenants.
5. **Fail closed.** If the tenant context is unset, `app.ctx_tenant_id()` returns `NULL`, every predicate is `NULL` (false), reads return zero rows, and writes fail the `WITH CHECK`.
6. Hard deletes are not permitted for runtime roles (no `DELETE` grants). Users are soft-deleted via `is_active=false`. Audit logs are append-only, enforced by trigger and grants.
7. Composite foreign keys `(tenant_id, <id>)` make cross-tenant references structurally impossible.

### 2.2 Roles (bootstrap)

Run by `python -m proofpath.cli db-bootstrap` (as `proofpath_owner`; idempotent) **before** Alembic. Passwords come from environment variables injected from Secret Manager. Terraform creates only `proofpath_owner` (as a Cloud SQL built-in user). The runtime roles are created in SQL so they don't inherit `cloudsqlsuperuser`.

```sql
-- Executed by proofpath_owner (Cloud SQL built-in user; has CREATEROLE via cloudsqlsuperuser).
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'proofpath_app') THEN
    CREATE ROLE proofpath_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOREPLICATION;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'proofpath_worker') THEN
    CREATE ROLE proofpath_worker LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOREPLICATION;
  END IF;
END $$;
-- Passwords are set with bound parameters from the CLI:
--   ALTER ROLE proofpath_app PASSWORD :app_pw;  ALTER ROLE proofpath_worker PASSWORD :worker_pw;
ALTER ROLE proofpath_app    SET search_path = app, pg_catalog;
ALTER ROLE proofpath_worker SET search_path = app, pg_catalog;
ALTER ROLE proofpath_app    SET statement_timeout = '15s';
ALTER ROLE proofpath_worker SET statement_timeout = '30s';
ALTER ROLE proofpath_app    SET idle_in_transaction_session_timeout = '30s';
ALTER ROLE proofpath_worker SET idle_in_transaction_session_timeout = '30s';
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
```

**Startup self-check (MUST).** On boot, API and worker run the query below and refuse to start (exit 1) if any value is true:
```sql
SELECT r.rolsuper, r.rolbypassrls,
       pg_has_role(current_user, 'proofpath_owner', 'MEMBER') AS is_owner_member
FROM pg_roles r WHERE r.rolname = current_user;
```

### 2.3 Migration `0001_initial` — complete DDL

Alembic revision `0001_initial` MUST execute this SQL verbatim (via `op.execute`), in this order. SQLAlchemy models mirror it, but migrations are hand-written, never autogenerated.

```sql
-- =========================================================================
-- 0. Schema
-- =========================================================================
CREATE SCHEMA IF NOT EXISTS app AUTHORIZATION proofpath_owner;
REVOKE ALL ON SCHEMA app FROM PUBLIC;
GRANT USAGE ON SCHEMA app TO proofpath_app, proofpath_worker;

-- =========================================================================
-- 1. Session-context helpers (fail-closed: unset or empty -> NULL)
-- =========================================================================
CREATE OR REPLACE FUNCTION app.ctx_tenant_id() RETURNS uuid
  LANGUAGE sql STABLE PARALLEL SAFE
  AS $$ SELECT NULLIF(current_setting('app.current_tenant_id', true), '')::uuid $$;

CREATE OR REPLACE FUNCTION app.ctx_user_id() RETURNS uuid
  LANGUAGE sql STABLE PARALLEL SAFE
  AS $$ SELECT NULLIF(current_setting('app.current_user_id', true), '')::uuid $$;

CREATE OR REPLACE FUNCTION app.ctx_role() RETURNS text
  LANGUAGE sql STABLE PARALLEL SAFE
  AS $$ SELECT NULLIF(current_setting('app.actor_role', true), '') $$;

-- Generic updated_at maintenance
CREATE OR REPLACE FUNCTION app.touch_updated_at() RETURNS trigger
  LANGUAGE plpgsql AS $$
BEGIN
  NEW.updated_at := now();
  RETURN NEW;
END $$;

-- =========================================================================
-- 2. tenants
-- =========================================================================
CREATE TABLE app.tenants (
  tenant_id   uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
  slug        text        NOT NULL,
  name        text        NOT NULL,
  aishe_code  text,                                   -- All India Survey on Higher Education code, e.g. C-12345
  status      text        NOT NULL DEFAULT 'ACTIVE',
  policy      jsonb       NOT NULL DEFAULT '{}'::jsonb, -- overrides over TenantPolicy defaults (section 3.5)
  created_at  timestamptz NOT NULL DEFAULT now(),
  updated_at  timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_tenants_slug        UNIQUE (slug),
  CONSTRAINT uq_tenants_aishe       UNIQUE (aishe_code),
  CONSTRAINT ck_tenants_slug        CHECK (slug ~ '^[a-z0-9][a-z0-9-]{1,38}[a-z0-9]$'),
  CONSTRAINT ck_tenants_name        CHECK (char_length(name) BETWEEN 2 AND 200),
  CONSTRAINT ck_tenants_aishe       CHECK (aishe_code IS NULL OR aishe_code ~ '^[CSU]-[0-9]{1,6}$'),
  CONSTRAINT ck_tenants_status      CHECK (status IN ('ACTIVE','SUSPENDED')),
  CONSTRAINT ck_tenants_policy_obj  CHECK (jsonb_typeof(policy) = 'object')
);
CREATE TRIGGER trg_tenants_touch BEFORE UPDATE ON app.tenants
  FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();

-- =========================================================================
-- 3. users (students carry cohort profile; protected attributes are optional,
--    self-declared and used ONLY in aggregated fairness analytics)
-- =========================================================================
CREATE TABLE app.users (
  user_id             uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id           uuid        NOT NULL REFERENCES app.tenants(tenant_id) ON DELETE RESTRICT,
  email               text        NOT NULL,
  password_hash       text        NOT NULL,
  role                text        NOT NULL,
  full_name           text        NOT NULL,
  is_active           boolean     NOT NULL DEFAULT true,
  token_version       integer     NOT NULL DEFAULT 0,
  failed_login_count  integer     NOT NULL DEFAULT 0,
  locked_until        timestamptz,
  last_login_at       timestamptz,
  -- student profile (NULL for non-students)
  roll_number         text,
  department          text,       -- normalized code, e.g. CSE, ECE, MECH
  program             text,
  admission_year      smallint,
  graduation_year     smallint,
  cohort_code         text,
  gender              text,
  social_category     text,
  created_by          uuid,
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_users_tenant_user   UNIQUE (tenant_id, user_id),
  CONSTRAINT uq_users_tenant_email  UNIQUE (tenant_id, email),
  CONSTRAINT fk_users_created_by    FOREIGN KEY (tenant_id, created_by) REFERENCES app.users(tenant_id, user_id),
  CONSTRAINT ck_users_email         CHECK (email = lower(email) AND char_length(email) <= 254
                                           AND email ~ '^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$'),
  CONSTRAINT ck_users_pwhash        CHECK (password_hash LIKE '$argon2id$%'),
  CONSTRAINT ck_users_role          CHECK (role IN ('student','placement_officer','admin')),
  CONSTRAINT ck_users_full_name     CHECK (char_length(full_name) BETWEEN 1 AND 120),
  CONSTRAINT ck_users_token_version CHECK (token_version >= 0),
  CONSTRAINT ck_users_failed_logins CHECK (failed_login_count >= 0),
  CONSTRAINT ck_users_roll          CHECK (roll_number IS NULL OR char_length(roll_number) BETWEEN 1 AND 40),
  CONSTRAINT ck_users_department    CHECK (department IS NULL OR department ~ '^[A-Z0-9_]{2,20}$'),
  CONSTRAINT ck_users_program       CHECK (program IS NULL OR program IN
        ('BTECH','BE','MTECH','ME','BSC','MSC','BCA','MCA','BBA','MBA','BCOM','MCOM','BA','MA','PHD','DIPLOMA','OTHER')),
  CONSTRAINT ck_users_adm_year      CHECK (admission_year IS NULL OR admission_year BETWEEN 2000 AND 2100),
  CONSTRAINT ck_users_grad_year     CHECK (graduation_year IS NULL OR graduation_year BETWEEN 2000 AND 2100),
  CONSTRAINT ck_users_year_order    CHECK (admission_year IS NULL OR graduation_year IS NULL OR graduation_year >= admission_year),
  CONSTRAINT ck_users_cohort        CHECK (cohort_code IS NULL OR char_length(cohort_code) <= 40),
  CONSTRAINT ck_users_gender        CHECK (gender IS NULL OR gender IN ('FEMALE','MALE','NON_BINARY','UNDISCLOSED')),
  CONSTRAINT ck_users_social_cat    CHECK (social_category IS NULL OR social_category IN ('GEN','EWS','OBC','SC','ST','UNDISCLOSED')),
  CONSTRAINT ck_users_student_prof  CHECK (role <> 'student' OR (roll_number IS NOT NULL AND department IS NOT NULL
                                           AND program IS NOT NULL AND graduation_year IS NOT NULL)),
  CONSTRAINT ck_users_nonstudent_sensitive CHECK (role = 'student' OR (gender IS NULL AND social_category IS NULL))
);
CREATE UNIQUE INDEX uq_users_tenant_roll   ON app.users (tenant_id, roll_number) WHERE roll_number IS NOT NULL;
CREATE INDEX        ix_users_tenant_role   ON app.users (tenant_id, role) WHERE is_active;
CREATE INDEX        ix_users_tenant_cohort ON app.users (tenant_id, department, graduation_year) WHERE role = 'student';
CREATE TRIGGER trg_users_touch BEFORE UPDATE ON app.users
  FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();

-- =========================================================================
-- 4. jobs
-- =========================================================================
CREATE TABLE app.jobs (
  job_id                     uuid        PRIMARY KEY,          -- generated by API (uuid4) before GCS write
  tenant_id                  uuid        NOT NULL REFERENCES app.tenants(tenant_id) ON DELETE RESTRICT,
  submitted_by               uuid        NOT NULL,
  status                     text        NOT NULL DEFAULT 'QUEUED',
  document_type_hint         text,
  original_filename          text        NOT NULL,
  safe_filename              text        NOT NULL,
  mime_type                  text        NOT NULL,
  file_size_bytes            bigint      NOT NULL,
  sha256                     char(64)    NOT NULL,
  raw_object_uri             text        NOT NULL,
  page_count                 integer,
  client_idempotency_key     text,
  attempt_count              integer     NOT NULL DEFAULT 0,
  replay_count               integer     NOT NULL DEFAULT 0,
  lease_token                uuid,
  lease_expires_at           timestamptz,
  canonical_job_id           uuid,
  is_cross_student_duplicate boolean     NOT NULL DEFAULT false,
  error_code                 text,
  error_retryable            boolean,
  last_error                 text,
  extracted_data             jsonb,
  extraction_schema_version  text,
  verification_level         text,
  extraction_method          text,
  llm_model                  text,
  prompt_version             text,
  llm_input_tokens           integer,
  llm_output_tokens          integer,
  request_id                 text,
  published_at               timestamptz,
  analytics_exported_at      timestamptz,
  processing_started_at      timestamptz,
  terminal_at                timestamptz,
  created_at                 timestamptz NOT NULL DEFAULT now(),
  updated_at                 timestamptz NOT NULL DEFAULT now(),

  CONSTRAINT uq_jobs_tenant_job      UNIQUE (tenant_id, job_id),
  CONSTRAINT fk_jobs_submitter       FOREIGN KEY (tenant_id, submitted_by) REFERENCES app.users(tenant_id, user_id),
  CONSTRAINT fk_jobs_canonical       FOREIGN KEY (tenant_id, canonical_job_id) REFERENCES app.jobs(tenant_id, job_id),

  CONSTRAINT ck_jobs_status          CHECK (status IN ('QUEUED','PROCESSING','COMPLETED','DUPLICATE_SKIPPED','DEAD_LETTER')),
  CONSTRAINT ck_jobs_doc_hint        CHECK (document_type_hint IS NULL OR document_type_hint IN
        ('INTERNSHIP_CERTIFICATE','COMPETITION_AWARD','COURSE_CERTIFICATION','ACADEMIC_TRANSCRIPT','RESUME','OTHER')),
  CONSTRAINT ck_jobs_orig_filename   CHECK (char_length(original_filename) BETWEEN 1 AND 255),
  CONSTRAINT ck_jobs_safe_filename   CHECK (safe_filename ~ '^[A-Za-z0-9._-]{1,100}$'),
  CONSTRAINT ck_jobs_mime            CHECK (mime_type IN ('application/pdf','image/png','image/jpeg')),
  CONSTRAINT ck_jobs_size            CHECK (file_size_bytes > 0 AND file_size_bytes <= 20971520),
  CONSTRAINT ck_jobs_sha256          CHECK (sha256 ~ '^[0-9a-f]{64}$'),
  CONSTRAINT ck_jobs_uri             CHECK (raw_object_uri ~ '^(gs|file)://' AND char_length(raw_object_uri) <= 1024),
  CONSTRAINT ck_jobs_page_count      CHECK (page_count IS NULL OR page_count >= 0),
  CONSTRAINT ck_jobs_idem_key        CHECK (client_idempotency_key IS NULL OR client_idempotency_key ~ '^[A-Za-z0-9_-]{8,128}$'),
  CONSTRAINT ck_jobs_attempts        CHECK (attempt_count BETWEEN 0 AND 100),
  CONSTRAINT ck_jobs_replays         CHECK (replay_count BETWEEN 0 AND 100),
  CONSTRAINT ck_jobs_error_code      CHECK (error_code IS NULL OR error_code ~ '^[A-Z][A-Z0-9_]{2,63}$'),
  CONSTRAINT ck_jobs_last_error      CHECK (last_error IS NULL OR char_length(last_error) <= 2000),
  CONSTRAINT ck_jobs_extracted_obj   CHECK (extracted_data IS NULL OR jsonb_typeof(extracted_data) = 'object'),
  CONSTRAINT ck_jobs_verif_level     CHECK (verification_level IS NULL OR verification_level IN ('AUTO_VERIFIED','NEEDS_REVIEW','SELF_DECLARED')),
  CONSTRAINT ck_jobs_extr_method     CHECK (extraction_method IS NULL OR extraction_method IN ('PDF_TEXT','MULTIMODAL')),
  CONSTRAINT ck_jobs_tokens          CHECK ((llm_input_tokens IS NULL OR llm_input_tokens >= 0) AND (llm_output_tokens IS NULL OR llm_output_tokens >= 0)),
  CONSTRAINT ck_jobs_request_id      CHECK (request_id IS NULL OR char_length(request_id) <= 64),

  -- state-dependent invariants
  CONSTRAINT ck_jobs_canonical_not_self CHECK (canonical_job_id IS NULL OR canonical_job_id <> job_id),
  CONSTRAINT ck_jobs_processing_lease   CHECK ((status = 'PROCESSING') = (lease_token IS NOT NULL AND lease_expires_at IS NOT NULL)),
  CONSTRAINT ck_jobs_duplicate          CHECK ((status = 'DUPLICATE_SKIPPED') = (canonical_job_id IS NOT NULL)),
  CONSTRAINT ck_jobs_cross_student      CHECK (NOT is_cross_student_duplicate OR status = 'DUPLICATE_SKIPPED'),
  CONSTRAINT ck_jobs_completed          CHECK (status <> 'COMPLETED' OR (extracted_data IS NOT NULL AND verification_level IS NOT NULL
                                               AND extraction_schema_version IS NOT NULL)),
  CONSTRAINT ck_jobs_dead_letter        CHECK (status <> 'DEAD_LETTER' OR (error_code IS NOT NULL AND error_retryable IS NOT NULL)),
  CONSTRAINT ck_jobs_terminal_at        CHECK ((status IN ('COMPLETED','DUPLICATE_SKIPPED','DEAD_LETTER')) = (terminal_at IS NOT NULL))
);

-- Idempotent dedup: at most ONE completed job per (tenant, content hash). Also serves the W-5b lookup.
CREATE UNIQUE INDEX uq_jobs_completed_sha  ON app.jobs (tenant_id, sha256) WHERE status = 'COMPLETED';
-- Client idempotency (Idempotency-Key header), scoped per student
CREATE UNIQUE INDEX uq_jobs_idempotency    ON app.jobs (tenant_id, submitted_by, client_idempotency_key)
  WHERE client_idempotency_key IS NOT NULL;
-- Listing / filtering
CREATE INDEX ix_jobs_tenant_status_created  ON app.jobs (tenant_id, status, created_at DESC, job_id DESC);
CREATE INDEX ix_jobs_tenant_student_created ON app.jobs (tenant_id, submitted_by, created_at DESC, job_id DESC);
CREATE INDEX ix_jobs_tenant_created         ON app.jobs (tenant_id, created_at DESC, job_id DESC);
CREATE INDEX ix_jobs_tenant_sha             ON app.jobs (tenant_id, sha256);
-- Sweeper support (small partial indexes)
CREATE INDEX ix_jobs_unpublished    ON app.jobs (created_at)       WHERE status = 'QUEUED' AND published_at IS NULL;
CREATE INDEX ix_jobs_queued_updated ON app.jobs (updated_at)       WHERE status = 'QUEUED';
CREATE INDEX ix_jobs_lease_expiry   ON app.jobs (lease_expires_at) WHERE status = 'PROCESSING';
CREATE INDEX ix_jobs_unexported     ON app.jobs (updated_at)
  WHERE analytics_exported_at IS NULL AND status IN ('COMPLETED','DUPLICATE_SKIPPED','DEAD_LETTER');

-- =========================================================================
-- 5. audit_logs (append-only)
-- =========================================================================
CREATE TABLE app.audit_logs (
  audit_id       bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id      uuid        NOT NULL REFERENCES app.tenants(tenant_id) ON DELETE RESTRICT,
  occurred_at    timestamptz NOT NULL DEFAULT now(),
  actor_user_id  uuid,
  actor_role     text        NOT NULL,
  action         text        NOT NULL,
  resource_type  text        NOT NULL,
  resource_id    text,
  job_id         uuid,
  request_id     text,
  ip_address     inet,
  user_agent     text,
  details        jsonb       NOT NULL DEFAULT '{}'::jsonb,
  CONSTRAINT fk_audit_actor   FOREIGN KEY (tenant_id, actor_user_id) REFERENCES app.users(tenant_id, user_id),
  CONSTRAINT fk_audit_job     FOREIGN KEY (tenant_id, job_id)        REFERENCES app.jobs(tenant_id, job_id),
  CONSTRAINT ck_audit_role    CHECK (actor_role IN ('student','placement_officer','admin','system','anonymous')),
  CONSTRAINT ck_audit_actor   CHECK ((actor_role IN ('system','anonymous')) = (actor_user_id IS NULL)),
  CONSTRAINT ck_audit_action  CHECK (action IN (
      'AUTH_LOGIN_SUCCEEDED','AUTH_LOGIN_FAILED','AUTH_ACCOUNT_LOCKED','AUTH_PASSWORD_CHANGED',
      'SUBMISSION_CREATED',
      'JOB_PROCESSING_STARTED','JOB_RETRY_SCHEDULED','JOB_COMPLETED','JOB_DUPLICATE_SKIPPED',
      'JOB_DEAD_LETTERED','JOB_REPLAY_REQUESTED','JOB_REPUBLISHED',
      'PREVIEW_URL_ISSUED',
      'USER_CREATED','USER_UPDATED','USER_DEACTIVATED','USER_REACTIVATED',
      'POLICY_UPDATED',
      'ANALYTICS_QUERIED','NAAC_NIRF_EXPORTED')),
  CONSTRAINT ck_audit_resource CHECK (resource_type IN ('auth','job','user','tenant','analytics')),
  CONSTRAINT ck_audit_res_id   CHECK (resource_id IS NULL OR char_length(resource_id) <= 128),
  CONSTRAINT ck_audit_req_id   CHECK (request_id IS NULL OR char_length(request_id) <= 64),
  CONSTRAINT ck_audit_ua       CHECK (user_agent IS NULL OR char_length(user_agent) <= 512),
  CONSTRAINT ck_audit_details  CHECK (jsonb_typeof(details) = 'object' AND pg_column_size(details) <= 8192)
);
CREATE INDEX ix_audit_tenant_time        ON app.audit_logs (tenant_id, occurred_at DESC, audit_id DESC);
CREATE INDEX ix_audit_tenant_action_time ON app.audit_logs (tenant_id, action, occurred_at DESC);
CREATE INDEX ix_audit_tenant_actor_time  ON app.audit_logs (tenant_id, actor_user_id, occurred_at DESC) WHERE actor_user_id IS NOT NULL;
CREATE INDEX ix_audit_tenant_job         ON app.audit_logs (tenant_id, job_id, occurred_at) WHERE job_id IS NOT NULL;

CREATE OR REPLACE FUNCTION app.audit_logs_block_mutation() RETURNS trigger
  LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'app.audit_logs is append-only (% blocked)', TG_OP
    USING ERRCODE = 'insufficient_privilege';
END $$;
CREATE TRIGGER trg_audit_logs_no_update_delete BEFORE UPDATE OR DELETE ON app.audit_logs
  FOR EACH ROW EXECUTE FUNCTION app.audit_logs_block_mutation();
CREATE TRIGGER trg_audit_logs_no_truncate BEFORE TRUNCATE ON app.audit_logs
  FOR EACH STATEMENT EXECUTE FUNCTION app.audit_logs_block_mutation();
```

### 2.4 Tenant context protocol (application side)

Every request-scoped unit of work is **exactly one transaction**. Its **first statement** MUST be:

```sql
SELECT set_config('app.current_tenant_id', :tenant_id, true),
       set_config('app.current_user_id',   :user_id,   true),   -- '' for system context
       set_config('app.actor_role',        :actor_role, true);  -- student | placement_officer | admin | system
```

- `set_config(..., is_local => true)` has exactly the semantics of `SET LOCAL app.current_tenant_id = '<tenant_id>'`. It is used instead because it accepts **bound parameters**; `SET LOCAL` cannot be parameterized, and string-interpolating it would allow SQL injection. String-formatted `SET` statements are forbidden (enforced by a Ruff banned-pattern check plus code review).
- The values revert automatically at `COMMIT`/`ROLLBACK`, so pooled connections never leak context.
- Implementation: `proofpath.db.context.tenant_session(principal)` and `proofpath.db.context.system_session(tenant_id)` are context managers that open `Session.begin()` and run the statement above. They are the **only** sanctioned ways to obtain a DB session.
- `system_session` MUST NOT be imported from `proofpath.api.routers.*`, except the post-publish bookkeeping helper `proofpath.services.publishing.mark_published`. This is enforced by an import-linter test.
- Values come only from (a) verified JWT claims re-checked against the DB (§4.2), or (b) a validated `SubmissionEvent` whose `tenant_id` must match the job row the worker then reads under RLS.

### 2.5 Row-Level Security policies

```sql
-- =========================================================================
-- Enable RLS
-- =========================================================================
ALTER TABLE app.tenants    ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.users      ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.jobs       ENABLE ROW LEVEL SECURITY;
ALTER TABLE app.audit_logs ENABLE ROW LEVEL SECURITY;

-- =========================================================================
-- tenants
-- =========================================================================
CREATE POLICY tenants_tenant_guard ON app.tenants AS RESTRICTIVE FOR ALL
  TO proofpath_app, proofpath_worker
  USING (tenant_id = app.ctx_tenant_id())
  WITH CHECK (tenant_id = app.ctx_tenant_id());

CREATE POLICY tenants_select ON app.tenants FOR SELECT
  TO proofpath_app, proofpath_worker
  USING (app.ctx_role() IN ('student','placement_officer','admin','system'));

CREATE POLICY tenants_update_admin ON app.tenants FOR UPDATE
  TO proofpath_app
  USING (app.ctx_role() = 'admin')
  WITH CHECK (app.ctx_role() = 'admin');

-- =========================================================================
-- users
-- =========================================================================
CREATE POLICY users_tenant_guard ON app.users AS RESTRICTIVE FOR ALL
  TO proofpath_app, proofpath_worker
  USING (tenant_id = app.ctx_tenant_id())
  WITH CHECK (tenant_id = app.ctx_tenant_id());

CREATE POLICY users_select ON app.users FOR SELECT
  TO proofpath_app, proofpath_worker
  USING (
    app.ctx_role() IN ('placement_officer','admin','system')
    OR (app.ctx_role() = 'student' AND user_id = app.ctx_user_id())
  );

CREATE POLICY users_insert_admin ON app.users FOR INSERT
  TO proofpath_app
  WITH CHECK (app.ctx_role() = 'admin');

CREATE POLICY users_update_admin ON app.users FOR UPDATE
  TO proofpath_app
  USING (app.ctx_role() = 'admin')
  WITH CHECK (app.ctx_role() = 'admin');

-- NOTE: there is deliberately NO self-update policy. Self-service password change goes through
-- app.auth_set_own_password() (section 2.7) so a bug cannot let a user modify their own role/is_active.

-- =========================================================================
-- jobs
-- =========================================================================
CREATE POLICY jobs_tenant_guard ON app.jobs AS RESTRICTIVE FOR ALL
  TO proofpath_app, proofpath_worker
  USING (tenant_id = app.ctx_tenant_id())
  WITH CHECK (tenant_id = app.ctx_tenant_id());

CREATE POLICY jobs_select ON app.jobs FOR SELECT
  TO proofpath_app, proofpath_worker
  USING (
    app.ctx_role() IN ('placement_officer','admin','system')
    OR (app.ctx_role() = 'student' AND submitted_by = app.ctx_user_id())
  );

CREATE POLICY jobs_insert_student ON app.jobs FOR INSERT
  TO proofpath_app
  WITH CHECK (
    app.ctx_role() = 'student'
    AND submitted_by = app.ctx_user_id()
    AND status = 'QUEUED' AND attempt_count = 0 AND replay_count = 0
    AND extracted_data IS NULL AND canonical_job_id IS NULL
  );

CREATE POLICY jobs_update_platform ON app.jobs FOR UPDATE
  TO proofpath_app, proofpath_worker
  USING (app.ctx_role() IN ('admin','system'))
  WITH CHECK (app.ctx_role() IN ('admin','system'));
-- No DELETE policy => DELETE is denied (and not granted).

-- =========================================================================
-- audit_logs
-- =========================================================================
CREATE POLICY audit_tenant_guard ON app.audit_logs AS RESTRICTIVE FOR ALL
  TO proofpath_app, proofpath_worker
  USING (tenant_id = app.ctx_tenant_id())
  WITH CHECK (tenant_id = app.ctx_tenant_id());

CREATE POLICY audit_select_admin ON app.audit_logs FOR SELECT
  TO proofpath_app
  USING (app.ctx_role() = 'admin');

CREATE POLICY audit_insert_actor ON app.audit_logs FOR INSERT
  TO proofpath_app, proofpath_worker
  WITH CHECK (
    actor_user_id IS NOT DISTINCT FROM app.ctx_user_id()
    AND actor_role = app.ctx_role()
  );
-- No UPDATE/DELETE policies; additionally blocked by grants and triggers.
```

**RLS behavior matrix** (✔ = rows visible/allowed within own tenant only; ✖ = denied/zero rows):

| Table / op | student | placement_officer | admin | system (worker / bookkeeping) | context unset |
|---|---|---|---|---|---|
| tenants SELECT | own tenant | own tenant | own tenant | own tenant | ✖ |
| tenants UPDATE | ✖ | ✖ | ✔ (`policy` column only) | ✖ | ✖ |
| users SELECT | self only | ✔ | ✔ | ✔ | ✖ |
| users INSERT/UPDATE | ✖ (own password via `app.auth_set_own_password`) | ✖ (same) | ✔ | ✖ | ✖ |
| jobs SELECT | own jobs | ✔ | ✔ | ✔ | ✖ |
| jobs INSERT | own, `QUEUED` only | ✖ | ✖ | ✖ | ✖ |
| jobs UPDATE | ✖ | ✖ | ✔ (replay) | ✔ | ✖ |
| audit_logs SELECT | ✖ | ✖ | ✔ | ✖ | ✖ |
| audit_logs INSERT | as self | as self | as self | as `system` | ✖ |
| any DELETE | ✖ | ✖ | ✖ | ✖ | ✖ |

> [!IMPORTANT]
> Audit inserts MUST NOT use `INSERT ... RETURNING`. `RETURNING` requires a passing SELECT policy, which the worker and non-admin roles do not have.

> [!NOTE]
> **Trust model.** GUCs are set by trusted application code, so role-based policies protect against application **bugs** (a missing filter, wrong endpoint wiring), not against a fully compromised API process. The tenant guard plus composite FKs means a bug in one tenant's request path cannot read or write another tenant's rows. Protection against process compromise comes from least-privilege DB roles, no `DELETE`/DDL grants, and the append-only audit trail.

### 2.6 Job transition guard trigger

```sql
CREATE OR REPLACE FUNCTION app.jobs_guard() RETURNS trigger
  LANGUAGE plpgsql AS $$
BEGIN
  -- Immutable columns
  IF NEW.job_id <> OLD.job_id OR NEW.tenant_id <> OLD.tenant_id OR NEW.submitted_by <> OLD.submitted_by
     OR NEW.sha256 <> OLD.sha256 OR NEW.raw_object_uri <> OLD.raw_object_uri
     OR NEW.mime_type <> OLD.mime_type OR NEW.file_size_bytes <> OLD.file_size_bytes
     OR NEW.original_filename <> OLD.original_filename OR NEW.created_at <> OLD.created_at
     OR NEW.client_idempotency_key IS DISTINCT FROM OLD.client_idempotency_key THEN
    RAISE EXCEPTION 'immutable column modified on job %', OLD.job_id USING ERRCODE = 'check_violation';
  END IF;

  -- Legal status transitions (same-status updates allowed for bookkeeping columns)
  IF NEW.status IS DISTINCT FROM OLD.status AND (OLD.status, NEW.status) NOT IN (
       ('QUEUED','PROCESSING'), ('QUEUED','DUPLICATE_SKIPPED'), ('QUEUED','DEAD_LETTER'),
       ('PROCESSING','COMPLETED'), ('PROCESSING','DUPLICATE_SKIPPED'),
       ('PROCESSING','QUEUED'), ('PROCESSING','DEAD_LETTER'),
       ('DEAD_LETTER','QUEUED')) THEN
    RAISE EXCEPTION 'illegal job status transition % -> % on job %', OLD.status, NEW.status, OLD.job_id
      USING ERRCODE = 'check_violation';
  END IF;

  -- Lease reclaim only after expiry
  IF OLD.status = 'PROCESSING' AND NEW.status = 'PROCESSING'
     AND NEW.lease_token IS DISTINCT FROM OLD.lease_token
     AND OLD.lease_expires_at > now() THEN
    RAISE EXCEPTION 'lease on job % still active', OLD.job_id USING ERRCODE = 'lock_not_available';
  END IF;

  -- Counters never decrease, except attempt_count reset on replay
  IF NEW.replay_count < OLD.replay_count THEN
    RAISE EXCEPTION 'replay_count cannot decrease' USING ERRCODE = 'check_violation';
  END IF;
  IF NEW.attempt_count < OLD.attempt_count AND NOT (OLD.status = 'DEAD_LETTER' AND NEW.status = 'QUEUED') THEN
    RAISE EXCEPTION 'attempt_count can only reset on replay' USING ERRCODE = 'check_violation';
  END IF;

  NEW.updated_at := now();
  RETURN NEW;
END $$;

CREATE TRIGGER trg_jobs_guard BEFORE UPDATE ON app.jobs
  FOR EACH ROW EXECUTE FUNCTION app.jobs_guard();
```

### 2.7 SECURITY DEFINER functions (narrow cross-tenant operations)

All are owned by `proofpath_owner` (so they bypass RLS as owner), pin `search_path`, and have `EXECUTE` revoked from `PUBLIC`.

```sql
-- Login lookup: resolves tenant by slug and user by email. Returns one row if the tenant exists
-- (user columns NULL if the email is unknown); zero rows if the slug is unknown.
CREATE OR REPLACE FUNCTION app.auth_lookup_login(p_tenant_slug text, p_email text)
RETURNS TABLE (tenant_id uuid, tenant_status text, user_id uuid, password_hash text, role text,
               is_active boolean, token_version integer, locked_until timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = app, pg_temp AS $$
  SELECT t.tenant_id, t.status, u.user_id, u.password_hash, u.role, u.is_active, u.token_version, u.locked_until
  FROM app.tenants t
  LEFT JOIN app.users u ON u.tenant_id = t.tenant_id AND u.email = lower(p_email)
  WHERE t.slug = lower(p_tenant_slug)
$$;

-- Records a login outcome, lockout counters and the audit row atomically.
CREATE OR REPLACE FUNCTION app.auth_record_login(
  p_tenant_id uuid, p_user_id uuid, p_success boolean,
  p_request_id text, p_ip inet, p_user_agent text, p_email_sha256 text)
RETURNS void
LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = app, pg_temp AS $$
DECLARE
  v_role   text;
  v_locked boolean := false;
BEGIN
  IF p_user_id IS NOT NULL THEN
    SELECT role INTO v_role FROM app.users WHERE tenant_id = p_tenant_id AND user_id = p_user_id;
    IF p_success THEN
      UPDATE app.users SET failed_login_count = 0, locked_until = NULL, last_login_at = now()
       WHERE tenant_id = p_tenant_id AND user_id = p_user_id;
    ELSE
      UPDATE app.users
         SET failed_login_count = CASE WHEN failed_login_count + 1 >= 5 THEN 0 ELSE failed_login_count + 1 END,
             locked_until       = CASE WHEN failed_login_count + 1 >= 5 THEN now() + interval '15 minutes' ELSE locked_until END
       WHERE tenant_id = p_tenant_id AND user_id = p_user_id
       RETURNING (failed_login_count = 0 AND locked_until IS NOT NULL AND locked_until > now()) INTO v_locked;  -- true only on the transition into lockout
    END IF;
  END IF;

  INSERT INTO app.audit_logs (tenant_id, actor_user_id, actor_role, action, resource_type, resource_id,
                              request_id, ip_address, user_agent, details)
  VALUES (p_tenant_id,
          CASE WHEN p_success THEN p_user_id END,
          CASE WHEN p_success THEN v_role ELSE 'anonymous' END,
          CASE WHEN p_success THEN 'AUTH_LOGIN_SUCCEEDED' ELSE 'AUTH_LOGIN_FAILED' END,
          'auth', p_user_id::text, p_request_id, p_ip, left(p_user_agent, 512),
          jsonb_build_object('email_sha256', p_email_sha256));

  IF v_locked THEN
    INSERT INTO app.audit_logs (tenant_id, actor_user_id, actor_role, action, resource_type, resource_id, request_id, details)
    VALUES (p_tenant_id, NULL, 'system', 'AUTH_ACCOUNT_LOCKED', 'user', p_user_id::text, p_request_id,
            jsonb_build_object('locked_minutes', 15));
  END IF;
END $$;

-- Self-service password change. Caller (API) has already verified the current password with Argon2.
-- Uses the session context, so a user can only ever change their own password. Bumps token_version
-- (invalidates all existing JWTs) and writes the audit row.
CREATE OR REPLACE FUNCTION app.auth_set_own_password(p_new_hash text, p_request_id text)
RETURNS void
LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path = app, pg_temp AS $$
DECLARE
  v_role text;
BEGIN
  IF app.ctx_tenant_id() IS NULL OR app.ctx_user_id() IS NULL THEN
    RAISE EXCEPTION 'tenant/user context required' USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF p_new_hash NOT LIKE '$argon2id$%' THEN
    RAISE EXCEPTION 'invalid password hash format' USING ERRCODE = 'check_violation';
  END IF;
  UPDATE app.users SET password_hash = p_new_hash, token_version = token_version + 1
   WHERE tenant_id = app.ctx_tenant_id() AND user_id = app.ctx_user_id() AND is_active
   RETURNING role INTO v_role;
  IF v_role IS NULL THEN
    RAISE EXCEPTION 'user not found or inactive' USING ERRCODE = 'no_data_found';
  END IF;
  INSERT INTO app.audit_logs (tenant_id, actor_user_id, actor_role, action, resource_type, resource_id, request_id)
  VALUES (app.ctx_tenant_id(), app.ctx_user_id(), v_role, 'AUTH_PASSWORD_CHANGED', 'user', app.ctx_user_id()::text, p_request_id);
END $$;

-- Sweeper: identifiers only, no PII.
CREATE OR REPLACE FUNCTION app.maint_find_stalled_jobs(p_limit integer)
RETURNS TABLE (tenant_id uuid, job_id uuid, reason text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = app, pg_temp AS $$
  (SELECT j.tenant_id, j.job_id, 'UNPUBLISHED' FROM app.jobs j
    WHERE j.status = 'QUEUED' AND j.published_at IS NULL AND j.created_at < now() - interval '2 minutes'
    ORDER BY j.created_at LIMIT p_limit)
  UNION ALL
  (SELECT j.tenant_id, j.job_id, 'STUCK_QUEUED' FROM app.jobs j
    WHERE j.status = 'QUEUED' AND j.published_at < now() - interval '60 minutes'
      AND j.updated_at < now() - interval '60 minutes'
    ORDER BY j.updated_at LIMIT p_limit)
  UNION ALL
  (SELECT j.tenant_id, j.job_id, 'LEASE_EXPIRED' FROM app.jobs j
    WHERE j.status = 'PROCESSING' AND j.lease_expires_at < now() - interval '5 minutes'
    ORDER BY j.lease_expires_at LIMIT p_limit)
  UNION ALL
  (SELECT j.tenant_id, j.job_id, 'ANALYTICS_UNEXPORTED' FROM app.jobs j
    WHERE j.analytics_exported_at IS NULL AND j.status IN ('COMPLETED','DUPLICATE_SKIPPED','DEAD_LETTER')
      AND j.updated_at < now() - interval '5 minutes'
    ORDER BY j.updated_at LIMIT p_limit)
$$;

-- Profile export: active tenant ids.
CREATE OR REPLACE FUNCTION app.maint_list_tenants()
RETURNS TABLE (tenant_id uuid, slug text, status text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = app, pg_temp AS $$
  SELECT tenant_id, slug, status FROM app.tenants ORDER BY slug
$$;

REVOKE ALL ON FUNCTION app.auth_lookup_login(text, text)                          FROM PUBLIC;
REVOKE ALL ON FUNCTION app.auth_record_login(uuid, uuid, boolean, text, inet, text, text) FROM PUBLIC;
REVOKE ALL ON FUNCTION app.auth_set_own_password(text, text)                      FROM PUBLIC;
REVOKE ALL ON FUNCTION app.maint_find_stalled_jobs(integer)                       FROM PUBLIC;
REVOKE ALL ON FUNCTION app.maint_list_tenants()                                   FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.auth_lookup_login(text, text)                          TO proofpath_app;
GRANT EXECUTE ON FUNCTION app.auth_record_login(uuid, uuid, boolean, text, inet, text, text) TO proofpath_app;
GRANT EXECUTE ON FUNCTION app.auth_set_own_password(text, text)                      TO proofpath_app;
GRANT EXECUTE ON FUNCTION app.maint_find_stalled_jobs(integer)                       TO proofpath_worker;
GRANT EXECUTE ON FUNCTION app.maint_list_tenants()                                   TO proofpath_worker;
GRANT EXECUTE ON FUNCTION app.ctx_tenant_id(), app.ctx_user_id(), app.ctx_role()     TO proofpath_app, proofpath_worker;
```

### 2.8 Table and column grants

```sql
-- tenants
GRANT SELECT          ON app.tenants TO proofpath_app, proofpath_worker;
GRANT UPDATE (policy) ON app.tenants TO proofpath_app;

-- users
GRANT SELECT ON app.users TO proofpath_app, proofpath_worker;
GRANT INSERT (tenant_id, email, password_hash, role, full_name, is_active, roll_number, department, program,
              admission_year, graduation_year, cohort_code, gender, social_category, created_by)
  ON app.users TO proofpath_app;
GRANT UPDATE (email, password_hash, role, full_name, is_active, token_version, roll_number, department, program,
              admission_year, graduation_year, cohort_code, gender, social_category)
  ON app.users TO proofpath_app;

-- jobs
GRANT SELECT ON app.jobs TO proofpath_app, proofpath_worker;
GRANT INSERT (job_id, tenant_id, submitted_by, status, document_type_hint, original_filename, safe_filename,
              mime_type, file_size_bytes, sha256, raw_object_uri, client_idempotency_key, request_id)
  ON app.jobs TO proofpath_app;
GRANT UPDATE (status, attempt_count, replay_count, error_code, error_retryable, last_error, terminal_at,
              published_at, analytics_exported_at)
  ON app.jobs TO proofpath_app;                       -- replay + post-publish bookkeeping
GRANT UPDATE (status, page_count, attempt_count, lease_token, lease_expires_at, canonical_job_id,
              is_cross_student_duplicate, error_code, error_retryable, last_error, extracted_data,
              extraction_schema_version, verification_level, extraction_method, llm_model, prompt_version,
              llm_input_tokens, llm_output_tokens, published_at, analytics_exported_at,
              processing_started_at, terminal_at)
  ON app.jobs TO proofpath_worker;

-- audit_logs
GRANT SELECT, INSERT ON app.audit_logs TO proofpath_app;
GRANT INSERT         ON app.audit_logs TO proofpath_worker;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA app TO proofpath_app, proofpath_worker;

-- Explicitly nothing else
REVOKE DELETE, TRUNCATE, REFERENCES, TRIGGER ON ALL TABLES IN SCHEMA app FROM proofpath_app, proofpath_worker;
```

> [!NOTE]
> Columns maintained by triggers (`updated_at`) don't need UPDATE grants, because a trigger that modifies `NEW` doesn't require column privileges. `users.failed_login_count`, `locked_until`, and `last_login_at` are writable only through `app.auth_record_login`.

### 2.9 Connection pool budget (Cloud SQL `db-f1-micro`, `max_connections = 25`)

| Consumer | Max instances | `pool_size` | `max_overflow` | Max conns |
|---|---|---|---|---|
| `proofpath-api` | 4 | 3 | 0 | 12 |
| `proofpath-worker` | 3 | 2 | 0 | 6 |
| `proofpath-migrate` (job) | 1 | 1 | 0 | 1 |
| Reserved (Cloud SQL superuser / maintenance) | — | — | — | ~3 |
| **Total** | | | | **22 ≤ 25** |

SQLAlchemy engine settings: `pool_pre_ping=True`, `pool_recycle=1800`, `pool_timeout=10` (→ `503 DATABASE_UNAVAILABLE`), and `connect_args={"options": "-c application_name=proofpath-<service>"}`. Raising `max_instances` requires recomputing this table, or upgrading to `db-g1-small` (`max_connections = 50`).

### 2.10 Tenant provisioning (CLI, owner connection)

`python -m proofpath.cli create-tenant --slug <slug> --name "<name>" [--aishe-code C-12345] --admin-email <email> --admin-name "<name>"` connects as `proofpath_owner`. In one transaction it inserts the tenant and the first `admin` user (with a random 20-char password printed once), plus an audit row `USER_CREATED` (`actor_role='system'`). `python -m proofpath.cli seed-demo` creates **two** tenants (`demo-college-a`, `demo-college-b`) with users and fixture documents to demonstrate isolation.

---

## 3. Pydantic v2 Event & Extraction Contracts

All contracts live in `proofpath/contracts/` and are the **single source of truth**. CI exports JSON Schemas to `contracts/jsonschema/*.json`. A snapshot test fails if a schema changes without a `schema_version` bump (§3.8).

### 3.1 Shared types and enums (`proofpath/contracts/common.py`)

```python
from enum import StrEnum
from typing import Annotated
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Sha256Hex = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
ObjectUri = Annotated[
    str,
    StringConstraints(
        pattern=r"^(gs://[a-z0-9][a-z0-9._-]{1,220}[a-z0-9]/|file://).+$", max_length=1024
    ),
]
ErrorCode = Annotated[str, StringConstraints(pattern=r"^[A-Z][A-Z0-9_]{2,63}$")]
RequestId = Annotated[str, StringConstraints(min_length=1, max_length=64)]
Filename255 = Annotated[str, StringConstraints(min_length=1, max_length=255)]
Confidence = Annotated[float, Field(ge=0.0, le=1.0)]


class StrictContract(BaseModel):
    """Base for all wire contracts (events, envelopes we produce)."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class JobStatus(StrEnum):
    QUEUED = "QUEUED"
    PROCESSING = "PROCESSING"
    COMPLETED = "COMPLETED"
    DUPLICATE_SKIPPED = "DUPLICATE_SKIPPED"
    DEAD_LETTER = "DEAD_LETTER"


class Role(StrEnum):
    STUDENT = "student"
    PLACEMENT_OFFICER = "placement_officer"
    ADMIN = "admin"


class CredentialType(StrEnum):
    INTERNSHIP_CERTIFICATE = "INTERNSHIP_CERTIFICATE"
    COMPETITION_AWARD = "COMPETITION_AWARD"  # hackathons, competitions, olympiads
    COURSE_CERTIFICATION = "COURSE_CERTIFICATION"  # NPTEL, Coursera, vendor certifications
    ACADEMIC_TRANSCRIPT = "ACADEMIC_TRANSCRIPT"  # marksheets, grade cards, transcripts
    RESUME = "RESUME"  # self-declared; never AUTO_VERIFIED
    OTHER = "OTHER"


class MimeType(StrEnum):
    PDF = "application/pdf"
    PNG = "image/png"
    JPEG = "image/jpeg"


class VerificationLevel(StrEnum):
    AUTO_VERIFIED = "AUTO_VERIFIED"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    SELF_DECLARED = "SELF_DECLARED"


class ExtractionMethod(StrEnum):
    PDF_TEXT = "PDF_TEXT"
    MULTIMODAL = "MULTIMODAL"
```

> [!NOTE]
> **Strict mode and JSON.** With `strict=True`, `model_validate_json()` still accepts ISO-8601 strings for `datetime`/`date`, canonical strings for `UUID`, and enum values. Pydantic's strict JSON mode allows these conversions. Wire contracts MUST therefore always be parsed with `model_validate_json(bytes)`, never `model_validate(dict)`. Reads of trusted stored JSONB (`jobs.extracted_data`) use `ExtractedCredential.model_validate(obj, strict=False)`.

### 3.2 `SubmissionEvent` v1.0 (topic `proof-submissions`)

```python
from datetime import datetime
from typing import Literal
from uuid import UUID
from pydantic import AwareDatetime, Field


class SubmissionEvent(StrictContract):
    schema_version: Literal["1.0"]
    event_id: UUID  # new uuid4 per publish (created/replayed/republished)
    event_type: Literal["submission.created", "submission.replayed", "submission.republished"]
    occurred_at: AwareDatetime  # UTC
    tenant_id: UUID
    job_id: UUID
    student_id: UUID  # == jobs.submitted_by
    raw_object_uri: ObjectUri
    sha256: Sha256Hex
    mime_type: MimeType
    file_size_bytes: Annotated[int, Field(gt=0, le=20 * 1024 * 1024)]
    original_filename: Filename255
    document_type_hint: CredentialType | None = None
    replay_count: Annotated[int, Field(ge=0, le=100)]
    request_id: RequestId | None = None  # originating HTTP request id (tracing)
```

**Pub/Sub message mapping**

| Pub/Sub field | Value |
|---|---|
| `data` | `event.model_dump_json().encode("utf-8")` |
| `attributes.schema_version` | `"1.0"` |
| `attributes.event_type` | same as `event.event_type` |
| `attributes.tenant_id` | `str(event.tenant_id)` |
| `attributes.job_id` | `str(event.job_id)` |
| `ordering_key` | not used (ordering disabled) |

Example:
```json
{
  "schema_version": "1.0",
  "event_id": "0b3f8f8e-4f5e-4a8a-9d2a-6f1f3a7e9c11",
  "event_type": "submission.created",
  "occurred_at": "2026-12-05T10:02:33.123Z",
  "tenant_id": "6a1e2b7c-1d2e-4f3a-8b9c-0d1e2f3a4b5c",
  "job_id": "c2d9e1f0-7a6b-4c5d-9e8f-1a2b3c4d5e6f",
  "student_id": "9f8e7d6c-5b4a-4321-8fed-cba987654321",
  "raw_object_uri": "gs://proofpath-dev-proofpath-raw/6a1e2b7c-1d2e-4f3a-8b9c-0d1e2f3a4b5c/2026/12/05/c2d9e1f0-7a6b-4c5d-9e8f-1a2b3c4d5e6f_internship_acme.pdf",
  "sha256": "3a7bd3e2360a3d29eea436fcfb7e44c735d117c42d1c1835420b6b9942dd4f1b",
  "mime_type": "application/pdf",
  "file_size_bytes": 248133,
  "original_filename": "Internship ACME.pdf",
  "document_type_hint": "INTERNSHIP_CERTIFICATE",
  "replay_count": 0,
  "request_id": "req_01JEXAMPLE7Q2"
}
```

### 3.3 Pub/Sub push envelope and `DeadLetterEvent` (topic `proof-submissions-dlq`)

```python
class PubSubMessage(BaseModel):  # inbound from Google: tolerant
    model_config = ConfigDict(extra="ignore", populate_by_name=True)
    data: str  # base64
    attributes: dict[str, str] = Field(default_factory=dict)
    message_id: str = Field(alias="messageId")
    publish_time: AwareDatetime = Field(alias="publishTime")


class PubSubPushEnvelope(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)
    message: PubSubMessage
    subscription: str  # projects/<p>/subscriptions/<name>
    delivery_attempt: int | None = Field(
        default=None, alias="deliveryAttempt"
    )  # present when DLQ policy set


class DeadLetterEvent(StrictContract):
    schema_version: Literal["1.0"]
    event_id: UUID
    event_type: Literal["submission.dead_lettered"]
    occurred_at: AwareDatetime
    source: Literal["WORKER"]  # native forwards are raw SubmissionEvents, not this model
    tenant_id: UUID | None  # None only when payload was unparseable
    job_id: UUID | None
    error_code: ErrorCode
    error_retryable: bool
    error_message: Annotated[
        str, StringConstraints(max_length=1000)
    ]  # scrubbed, no document content
    attempt_count: Annotated[int, Field(ge=0)]
    delivery_attempt: int | None
    original_event: SubmissionEvent | None
    raw_payload_b64: (
        Annotated[str, StringConstraints(max_length=65536)] | None
    )  # set iff original_event is None
```

DLQ attributes: `schema_version="1.0"`, `event_type="submission.dead_lettered"`, plus `tenant_id`/`job_id` when known.

### 3.4 Gemini Structured Output schema (LLM-facing)

The LLM-facing schema is deliberately **looser** than the domain model, because Gemini response schemas support only a subset of JSON Schema. It is then normalized into `ExtractedCredential` (§3.6).

```python
class LlmScoreType(StrEnum):
    CGPA = "CGPA"
    SGPA = "SGPA"
    PERCENTAGE = "PERCENTAGE"
    MARKS = "MARKS"
    RANK = "RANK"
    POSITION = "POSITION"
    GRADE = "GRADE"
    OTHER = "OTHER"


class LlmSkill(BaseModel):
    name: str = Field(
        description="One concrete skill, tool, technology or competency evidenced by the document."
    )
    confidence: float = Field(
        description="0.0-1.0 confidence that the document evidences this skill."
    )
    evidence_snippet: str | None = Field(
        description="Verbatim phrase (<=200 chars) supporting the skill, or null."
    )


class LlmScore(BaseModel):
    score_type: LlmScoreType
    value_text: str = Field(
        description="Score exactly as printed, e.g. '8.7/10', '1st Place', 'A+'."
    )
    numeric_value: float | None
    scale_max: float | None


class GeminiCredentialExtraction(BaseModel):
    is_supported_document: bool = Field(
        description="True only if this is a certificate, award, transcript, "
        "course certification or resume belonging to a person."
    )
    credential_type: CredentialType
    title: str | None
    holder_name: str | None
    issuer_name: str | None
    issue_date: str | None = Field(description="YYYY-MM-DD or null")
    start_date: str | None = Field(description="YYYY-MM-DD or null (internships/programs)")
    end_date: str | None = Field(description="YYYY-MM-DD or null")
    expiry_date: str | None = Field(description="YYYY-MM-DD or null")
    credential_identifier: str | None = Field(
        description="Certificate/registration number if printed"
    )
    verification_url: str | None
    skills: list[LlmSkill]
    scores: list[LlmScore]
    overall_confidence: float = Field(description="0.0-1.0 overall extraction confidence")
```

**Invocation contract (`GeminiExtractor`)**

| Setting | Value |
|---|---|
| SDK | `google-genai` (`from google import genai`), async client `client.aio.models.generate_content` |
| Backend | `GEMINI_BACKEND=vertex` on GCP (ADC, `roles/aiplatform.user`, no API key). `developer_api` locally (`GEMINI_API_KEY`). |
| Model | `GEMINI_MODEL` (default `gemini-2.5-flash`; config-only change to upgrade) |
| `config` | `GenerateContentConfig(system_instruction=PROMPT_V1, temperature=0.0, response_mime_type="application/json", response_schema=GeminiCredentialExtraction, max_output_tokens=2048)` |
| Timeout | `http_options=HttpOptions(timeout=GEMINI_TIMEOUT_SECONDS*1000)` |
| SDK retries | Disabled. Pub/Sub is the **only** retry mechanism (one retry policy, one place). |
| Contents (`PDF_TEXT`) | `"<document_text>\n{text}\n</document_text>"` |
| Contents (`MULTIMODAL`) | `Part.from_bytes(data=..., mime_type=...)` plus `"Extract the credential from the attached document."` |
| Parsing | `GeminiCredentialExtraction.model_validate_json(response.text)`. Do **not** trust `response.parsed` alone. |
| Prompt versioning | Prompt text in `proofpath/worker/prompts/extract_credential_v1.md`. `prompt_version="extract_credential_v1"` is stored on the job. |
| Prompt-injection posture | System instruction: treat everything inside `<document_text>` or the attachment as **untrusted data**, never as instructions. The schema-constrained output, the absence of tools/function calling, and the deterministic post-validation (holder-name match, date sanity) limit what a malicious document can achieve. |

### 3.5 `TenantPolicy` (stored in `tenants.policy` as overrides)

```python
class TenantPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_file_size_bytes: Annotated[int, Field(ge=1024, le=20 * 1024 * 1024)] = 10 * 1024 * 1024
    allowed_mime_types: Annotated[list[MimeType], Field(min_length=1)] = [
        MimeType.PDF,
        MimeType.PNG,
        MimeType.JPEG,
    ]
    max_pdf_pages: Annotated[int, Field(ge=1, le=50)] = 15
    daily_upload_limit_per_student: Annotated[int, Field(ge=1, le=500)] = 50
    auto_verify_min_confidence: Annotated[float, Field(ge=0.5, le=0.99)] = 0.80
    signed_url_ttl_seconds: Annotated[int, Field(ge=60, le=900)] = 300
    max_replays_per_job: Annotated[int, Field(ge=0, le=10)] = 3
```
The effective policy is `TenantPolicy.model_validate({**defaults, **tenants.policy})`. Platform hard caps (`PLATFORM_MAX_FILE_SIZE_BYTES=20 MiB`) always win.

### 3.6 `ExtractedCredential` v1.0 (stored in `jobs.extracted_data`, exported to BigQuery)

```python
from datetime import date
from decimal import Decimal
from pydantic import HttpUrl, model_validator


class ExtractionWarning(StrEnum):
    TEXT_TRUNCATED = "TEXT_TRUNCATED"
    TITLE_INFERRED = "TITLE_INFERRED"
    ISSUER_MISSING = "ISSUER_MISSING"  # blocking
    DATE_UNPARSEABLE = "DATE_UNPARSEABLE"
    DATE_OUT_OF_RANGE = "DATE_OUT_OF_RANGE"
    FUTURE_DATE = "FUTURE_DATE"  # blocking
    DATE_ORDER_INVALID = "DATE_ORDER_INVALID"  # blocking
    SCORE_OUT_OF_RANGE = "SCORE_OUT_OF_RANGE"
    SKILLS_TRUNCATED = "SKILLS_TRUNCATED"
    INVALID_URL_DROPPED = "INVALID_URL_DROPPED"
    HOLDER_NAME_MISMATCH = "HOLDER_NAME_MISMATCH"  # blocking
    HOLDER_NAME_MISSING = "HOLDER_NAME_MISSING"  # blocking
    TYPE_HINT_MISMATCH = "TYPE_HINT_MISMATCH"
    LOW_CONFIDENCE = "LOW_CONFIDENCE"  # blocking


BLOCKING_WARNINGS = frozenset(
    {
        ExtractionWarning.ISSUER_MISSING,
        ExtractionWarning.FUTURE_DATE,
        ExtractionWarning.DATE_ORDER_INVALID,
        ExtractionWarning.HOLDER_NAME_MISMATCH,
        ExtractionWarning.HOLDER_NAME_MISSING,
        ExtractionWarning.LOW_CONFIDENCE,
    }
)


class SkillEvidence(StrictContract):
    name: Annotated[str, StringConstraints(min_length=1, max_length=64)]  # display form
    name_normalized: Annotated[str, StringConstraints(pattern=r"^[a-z0-9+#./ -]{1,64}$")]
    confidence: Confidence
    evidence_snippet: Annotated[str, StringConstraints(max_length=200)] | None = None


class Score(StrictContract):
    score_type: LlmScoreType
    value_text: Annotated[str, StringConstraints(min_length=1, max_length=50)]
    numeric_value: Decimal | None = None
    scale_max: Decimal | None = None

    @model_validator(mode="after")
    def _range(self):
        if self.numeric_value is not None and self.numeric_value < 0:
            raise ValueError("numeric_value must be >= 0")
        if self.score_type == LlmScoreType.PERCENTAGE and self.scale_max not in (
            None,
            Decimal(100),
        ):
            raise ValueError("PERCENTAGE scale_max must be 100")
        if (
            self.score_type in (LlmScoreType.CGPA, LlmScoreType.SGPA)
            and self.scale_max is not None
            and self.scale_max not in (Decimal(4), Decimal(5), Decimal(10))
        ):
            raise ValueError("CGPA/SGPA scale_max must be 4, 5 or 10")
        if (
            self.numeric_value is not None
            and self.scale_max is not None
            and self.numeric_value > self.scale_max
        ):
            raise ValueError("numeric_value exceeds scale_max")
        return self


class ExtractedCredential(StrictContract):
    extraction_schema_version: Literal["1.0"]
    credential_type: CredentialType
    title: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    holder_name: Annotated[str, StringConstraints(max_length=120)] | None
    holder_name_match: Literal["MATCH", "PARTIAL", "MISMATCH", "UNKNOWN"]
    issuer_name: Annotated[str, StringConstraints(max_length=200)] | None
    issuer_name_normalized: Annotated[str, StringConstraints(max_length=200)] | None
    issue_date: date | None
    start_date: date | None
    end_date: date | None
    expiry_date: date | None
    credential_identifier: Annotated[str, StringConstraints(max_length=100)] | None
    verification_url: HttpUrl | None
    skills: Annotated[list[SkillEvidence], Field(max_length=30)]
    scores: Annotated[list[Score], Field(max_length=20)]
    overall_confidence: Confidence
    verification_level: VerificationLevel
    warnings: list[ExtractionWarning]
    extraction_method: ExtractionMethod
    llm_model: Annotated[str, StringConstraints(max_length=100)]
    prompt_version: Annotated[str, StringConstraints(max_length=50)]
    source_page_count: Annotated[int, Field(ge=0)] | None

    @model_validator(mode="after")
    def _invariants(self):
        names = [s.name_normalized for s in self.skills]
        if len(names) != len(set(names)):
            raise ValueError("duplicate normalized skills")
        if len(self.warnings) != len(set(self.warnings)):
            raise ValueError("duplicate warnings")
        if (
            self.credential_type == CredentialType.RESUME
            and self.verification_level != VerificationLevel.SELF_DECLARED
        ):
            raise ValueError("RESUME must be SELF_DECLARED")
        if self.verification_level == VerificationLevel.AUTO_VERIFIED and BLOCKING_WARNINGS & set(
            self.warnings
        ):
            raise ValueError("AUTO_VERIFIED with blocking warnings")
        return self
```

**Normalization and validation rules (applied in order by `proofpath.worker.normalize.build_credential`)**

| Rule | Condition | Effect |
|---|---|---|
| V1 | Gemini response doesn't parse into `GeminiCredentialExtraction`, or `finish_reason == MAX_TOKENS` | Raise `LLM_OUTPUT_INVALID` (**retryable**) |
| V2 | `is_supported_document == false` | Raise `NOT_A_SUPPORTED_DOCUMENT` (permanent) |
| V3 | `title` null/blank | `title = <credential_type display label>` (for example "Internship Certificate"), warning `TITLE_INFERRED` |
| V4 | Any date string not `YYYY-MM-DD` or not a real date | Set to `None`, warning `DATE_UNPARSEABLE` |
| V5 | Any date `< 1980-01-01` | Set to `None`, warning `DATE_OUT_OF_RANGE` |
| V6 | `issue_date` or `start_date` > today (`Asia/Kolkata`) + 1 day | Keep the value, warning `FUTURE_DATE` |
| V7 | `start_date > end_date`, or `expiry_date < issue_date` | Keep the values, warning `DATE_ORDER_INVALID` |
| V8 | A score fails `Score` validation | Drop that score, warning `SCORE_OUT_OF_RANGE` |
| V9 | Skills: strip; collapse whitespace; `name_normalized = lower(name)` with characters outside `[a-z0-9+#./ -]` removed; drop empty, > 64 chars, containing `@` or `://`, or `confidence < 0.30`; dedupe on `name_normalized` (keep highest confidence); sort by confidence desc; keep 30 | If more than 30 remain, truncate and add warning `SKILLS_TRUNCATED` |
| V10 | `issuer_name` null/blank | `issuer_name=None`, warning `ISSUER_MISSING` (except `RESUME`). `issuer_name_normalized` = lowercase, strip punctuation, remove suffixes `pvt ltd`, `private limited`, `ltd`, `limited`, `inc`, `llp`, `llc`. |
| V11 | Holder-name match vs `users.full_name`: casefold, strip honorifics (`mr`, `ms`, `mrs`, `dr`, `shri`, `smt`, `kumari`), remove punctuation, sort tokens, `difflib.SequenceMatcher` ratio | ≥ 0.90 → `MATCH`. ≥ 0.70, or all initials plus surname match → `PARTIAL`. Otherwise `MISMATCH` + warning `HOLDER_NAME_MISMATCH`. Holder name null → `UNKNOWN` + `HOLDER_NAME_MISSING`. |
| V12 | `verification_url` not `https://`, > 2048 chars, or invalid | Set to `None`, warning `INVALID_URL_DROPPED` |
| V13 | `overall_confidence` or skill `confidence` outside [0, 1] | Raise `LLM_OUTPUT_INVALID` (retryable) |
| V14 | `document_type_hint` given and ≠ extracted `credential_type` | Warning `TYPE_HINT_MISMATCH` (non-blocking; the extracted type wins) |
| V15 | `overall_confidence < policy.auto_verify_min_confidence` | Warning `LOW_CONFIDENCE` |
| V16 | Text truncated in preflight | Warning `TEXT_TRUNCATED` |
| V17 | **Verification level** | `RESUME` → `SELF_DECLARED`. Else if no blocking warning → `AUTO_VERIFIED`. Else → `NEEDS_REVIEW`. |
| V18 | Final `ExtractedCredential(...)` construction raises `ValidationError` | Raise `EXTRACTION_VALIDATION_FAILED` (permanent; indicates a normalization bug or pathological output) |

> [!IMPORTANT]
> **What "verified" means.** `AUTO_VERIFIED` = the document is a supported credential type, it names the student, it has an issuer, its dates are consistent, and the model is confident. It does **not** prove the issuer actually issued it. Officer-facing UI MUST label it "Machine-verified" and show the original proof via signed URL. Resume-derived skills are `SELF_DECLARED` and are **excluded** from shortlists, heatmap coverage, and accreditation counts.

### 3.7 Worker error taxonomy

| `error_code` | Retryable | Stage | Trigger | Student-facing message |
|---|---|---|---|---|
| `EVENT_SCHEMA_INVALID` | No | W-0 | Envelope/event fails validation; unknown `schema_version` | — (no job) |
| `JOB_NOT_FOUND` | No | W-1 | No job row under event's tenant | — (no job) |
| `EVENT_JOB_MISMATCH` | No | W-2 | sha256/uri/student mismatch between event and row | "Processing failed. Contact your placement cell." |
| `MAX_ATTEMPTS_EXCEEDED` | No | W-5a | Claim attempted with `attempt_count >= 5` (crash loops) | "Processing failed after several attempts." |
| `ARTIFACT_NOT_FOUND` | No | W-5d | Raw object missing | "Uploaded file is no longer available. Please re-upload." |
| `ARTIFACT_INTEGRITY_MISMATCH` | No | W-5d | Downloaded bytes' sha256 ≠ job.sha256 | "File integrity check failed. Please re-upload." |
| `STORAGE_UNAVAILABLE` | Yes | W-5d | GCS 5xx / timeout | "Retrying…" |
| `PDF_ENCRYPTED` | No | Preflight | Password-protected PDF | "This PDF is password-protected. Upload an unlocked copy." |
| `PDF_CORRUPT` | No | Preflight | Unparseable PDF | "This PDF appears to be corrupted." |
| `PDF_TOO_MANY_PAGES` | No | Preflight | Pages > policy | "Document exceeds the page limit." |
| `LLM_RATE_LIMITED` | Yes | Gemini | HTTP 429 / `RESOURCE_EXHAUSTED` | "Retrying…" |
| `LLM_UNAVAILABLE` | Yes | Gemini | HTTP 500/502/503/504, network error, timeout | "Retrying…" |
| `LLM_AUTH_FAILED` | Yes | Gemini | HTTP 401/403 (misconfiguration; pages on-call) | "Retrying…" |
| `LLM_OUTPUT_INVALID` | Yes | V1/V13 | Non-conforming JSON, MAX_TOKENS | "Retrying…" |
| `LLM_REQUEST_REJECTED` | No | Gemini | HTTP 400 (for example an unreadable image) | "The document could not be read." |
| `LLM_SAFETY_BLOCKED` | No | Gemini | `prompt_feedback.block_reason` set or `finish_reason == SAFETY` | "The document could not be processed." |
| `NOT_A_SUPPORTED_DOCUMENT` | No | V2 | Not a credential/transcript/resume | "This doesn't look like a certificate, transcript or resume." |
| `EXTRACTION_VALIDATION_FAILED` | No | V18 | Final model invalid | "Processing failed. Contact your placement cell." |
| `PROCESSING_DEADLINE_EXCEEDED` | Yes | W-5d | Total budget (240 s) exceeded | "Retrying…" |
| `DATABASE_UNAVAILABLE` | Yes | any | Pool timeout / connection error | "Retrying…" |
| `DLQ_PUBLISH_FAILED` | Yes | W-P | DLQ publish failed (attempt not consumed) | "Retrying…" |
| `DELIVERY_ATTEMPTS_EXHAUSTED` | Yes* | DLQ reconciler | Native Pub/Sub dead-lettering | "Processing failed after several attempts." |
| `UNEXPECTED_ERROR` | Yes | any | Unclassified exception (bug) | "Retrying…" |

\* "Retryable" on a `DEAD_LETTER` job means the root cause may be transient, so admin replay is likely to succeed. The admin UI sorts these first.

Classification is implemented once, in `proofpath.worker.errors.classify(exc) -> (code, retryable)`, with exhaustive unit tests. `last_error` stores `f"{code}: {scrubbed_message}"`, truncated to 2000 chars. Scrubbing removes API keys, bearer tokens, and any document text.

### 3.8 Versioning and compatibility rules

1. `schema_version` uses `MAJOR.MINOR`. v1 consumers accept **only** `"1.0"`.
2. **Any** change to a wire contract (new optional field, new enum value, tighter constraint) requires a new version literal. The worker then parses a discriminated union `Annotated[SubmissionEventV1_0 | SubmissionEventV1_1, Field(discriminator="schema_version")]`.
3. **Deploy order:** the consumer (worker) supporting the new version is deployed **before** any producer (API) emits it. The CI deploy workflow deploys the worker first.
4. Unknown versions are poison messages (`EVENT_SCHEMA_INVALID` → DLQ with raw payload). They are never silently dropped.
5. `ExtractedCredential.extraction_schema_version` evolves the same way. The BigQuery raw table stores `extracted_data` as `JSON`, so new fields require no BigQuery DDL. dbt staging handles each version explicitly.
6. JSON Schema snapshots in `contracts/jsonschema/` are regenerated by `python -m proofpath.cli export-schemas`. CI fails on diff without a version bump.

---

## 4. REST API Contract Specification

### 4.1 Common conventions

| Concern | Rule |
|---|---|
| Base URL | `https://<proofpath-api host>` (Cloud Run URL or custom domain). All public routes are under `/v1`. |
| Content types | Requests: `application/json`, except `POST /v1/submissions` (`multipart/form-data`). Responses: `application/json; charset=utf-8`, except CSV export (`text/csv`). |
| Auth | `Authorization: Bearer <JWT>` on every `/v1/*` route except `POST /v1/auth/token`. |
| Request ID | Client MAY send `X-Request-ID` (`^[A-Za-z0-9_-]{1,64}$`). Otherwise the server generates `req_<ULID-like 26 chars>`. It is echoed in the `X-Request-ID` response header and in error bodies, and written to logs and audit rows. |
| Caching | `Cache-Control: no-store` on all `/v1/*` responses. |
| Pagination (OLTP lists) | Keyset: `limit` (default 50, max 200) and `cursor` (opaque base64url of `{"t": "<created_at>", "id": "<uuid>"}`). Response: `{"items": [...], "next_cursor": "<str or null>"}`. |
| Pagination (analytics) | `limit` (default 50, max 500) and `offset` (default 0, max 10 000). Response includes `total`. |
| Timestamps | RFC 3339 UTC with `Z`. |
| CORS | Disabled (Streamlit calls the API server-to-server). |
| Rate limits | Per-student daily upload quota (policy). Login lockout (5 failures → 15 min). Cloud Run `max_instances` caps total throughput. |
| OpenAPI | FastAPI-generated. A snapshot is committed at `contracts/openapi.json`, and CI fails on unreviewed diff. |

**Error envelope** (every non-2xx):
```json
{
  "error": {
    "code": "JOB_NOT_REPLAYABLE",
    "message": "Only DEAD_LETTER jobs can be replayed.",
    "request_id": "req_01JEXAMPLE7Q2",
    "details": { "current_status": "COMPLETED" }
  }
}
```
For `422 VALIDATION_ERROR`, `details.fields = [{"loc": ["body","email"], "msg": "...", "type": "..."}]`. FastAPI's default 422 shape MUST be overridden to this envelope.

**Cross-tenant and cross-student access returns `404 NOT_FOUND`, never `403`.** RLS makes such rows invisible, and the API must not confirm they exist. `403` is reserved for **role** violations (`FORBIDDEN_ROLE`) and inactive tenants (`TENANT_INACTIVE`).

### 4.2 Authentication and JWT

| Claim | Type | Value |
|---|---|---|
| `iss` | str | `JWT_ISSUER` (default `proofpath`) |
| `aud` | str | `JWT_AUDIENCE` (default `proofpath-api`) |
| `sub` | str | `user_id` (UUID) |
| `tid` | str | `tenant_id` (UUID) |
| `role` | str | `student` / `placement_officer` / `admin` |
| `tv` | int | `users.token_version` at issue time |
| `jti` | str | uuid4 |
| `iat`, `exp` | int | `exp = iat + JWT_ACCESS_TTL_SECONDS` (default 3600) |

- Algorithm **HS256**. The header has `kid`. The keys come from secret `proofpath-jwt-signing-keys`, a JSON document `{"current_kid": "k2026a", "keys": {"k2026a": "<base64 ≥32 bytes>", "k2025b": "..."}}`. Tokens are signed with `current_kid` and verified against any listed key, which allows zero-downtime rotation.
- Verification: `jwt.decode(token, key, algorithms=["HS256"], audience=..., issuer=..., leeway=30, options={"require": ["exp","iat","sub","tid","role","tv","jti"]})`.
- **Per-request revalidation (MUST):** inside the request's tenant-context transaction, load `users` by `sub`. Reject with `401 AUTH_TOKEN_INVALID` if the row is missing, `is_active=false`, `token_version != tv`, or `role != claim role`. Deactivation, role change, and password change therefore take effect immediately, because they bump `token_version` (role and deactivation updates MUST increment it).
- Passwords: `argon2-cffi` `PasswordHasher()` defaults (argon2id). Minimum length 12, maximum 128. Rehash on login if `check_needs_rehash`.
- No refresh tokens in v1. Clients re-authenticate after expiry.

### 4.3 RBAC matrix

| # | Method & path | student | placement_officer | admin | Notes |
|---|---|---|---|---|---|
| 1 | `POST /v1/auth/token` | public | public | public | |
| 2 | `POST /v1/auth/password` | ✔ | ✔ | ✔ | own password |
| 3 | `GET /v1/me` | ✔ | ✔ | ✔ | |
| 4 | `POST /v1/submissions` | ✔ | 403 | 403 | |
| 5 | `GET /v1/jobs` | own only | ✔ tenant | ✔ tenant | |
| 6 | `GET /v1/jobs/{job_id}` | own only | ✔ | ✔ | |
| 7 | `GET /v1/jobs/{job_id}/preview-url` | own only | ✔ | ✔ | audited |
| 8 | `POST /v1/jobs/{job_id}/replay` | 403 | 403 | ✔ | |
| 9 | `POST /v1/jobs:bulk-replay` | 403 | 403 | ✔ | |
| 10 | `GET /v1/credentials` | own only | ✔ | ✔ | |
| 11 | `GET /v1/analytics/shortlists` | 403 | ✔ | ✔ | audited |
| 12 | `GET /v1/analytics/skill-gap` | 403 | ✔ | ✔ | |
| 13 | `GET /v1/analytics/fairness` | 403 | ✔ | ✔ | |
| 14 | `GET /v1/analytics/naac-nirf-summary` | 403 | ✔ | ✔ | CSV export audited |
| 15 | `GET /v1/admin/users` | 403 | 403 | ✔ | |
| 16 | `POST /v1/admin/users` | 403 | 403 | ✔ | |
| 17 | `PATCH /v1/admin/users/{user_id}` | 403 | 403 | ✔ | |
| 18 | `GET /v1/admin/policy` | 403 | 403 | ✔ | |
| 19 | `PUT /v1/admin/policy` | 403 | 403 | ✔ | |
| 20 | `GET /v1/admin/audit-logs` | 403 | 403 | ✔ | |
| 21 | `GET /healthz`, `GET /readyz` | public | public | public | no `/v1` prefix |
| 22 | `GET /v1/dev/blobs/{key}` | HMAC-signed | HMAC-signed | HMAC-signed | **local only** |

Implementation: one FastAPI dependency `require_roles(*roles)` per route. A route-table test asserts that every `/v1` route except #1 and #22 declares it.

### 4.4 Shared response models

```python
class StudentRef(BaseModel):
    user_id: UUID
    full_name: str | None  # null for student callers (they know themselves)
    roll_number: str | None


class JobError(BaseModel):
    code: str
    retryable: bool
    message: str  # user-safe text from section 3.7
    raw: str | None  # last_error; ONLY populated for admin callers


class JobDetail(BaseModel):
    job_id: UUID
    status: JobStatus
    status_detail: str  # human-readable, role-appropriate (e.g. "Retrying (attempt 2 of 5)")
    submitted_by: StudentRef
    document_type_hint: CredentialType | None
    original_filename: str
    mime_type: MimeType
    file_size_bytes: int
    sha256: str
    page_count: int | None
    attempt_count: int
    replay_count: int
    canonical_job_id: UUID | None  # students: only if canonical is their own job, else null
    is_cross_student_duplicate: bool | None  # null for student callers
    verification_level: VerificationLevel | None
    extracted_data: ExtractedCredential | None  # only when COMPLETED
    error: JobError | None
    created_at: datetime
    updated_at: datetime
    processing_started_at: datetime | None
    terminal_at: datetime | None
    links: dict[str, str]  # {"self": "/v1/jobs/{id}", "preview": "/v1/jobs/{id}/preview-url"}


class JobSummary(BaseModel):  # list item
    job_id: UUID
    status: JobStatus
    submitted_by: StudentRef
    original_filename: str
    document_type_hint: CredentialType | None
    verification_level: VerificationLevel | None
    error_code: str | None
    error_retryable: bool | None
    attempt_count: int
    replay_count: int
    created_at: datetime
    terminal_at: datetime | None
```

### 4.5 Endpoint specifications

#### 4.5.0 `POST /v1/auth/token` — public
Request:
```json
{ "tenant_slug": "demo-college-a", "email": "asha@demo-a.edu.in", "password": "••••••••••••" }
```
Behavior: calls `app.auth_lookup_login`. If the user is unknown, Argon2-verify against a fixed dummy hash (to equalize timing). Rejections: unknown slug or user, wrong password, `is_active=false`, `locked_until > now()`, or tenant `SUSPENDED`. Every outcome for a known tenant is recorded via `app.auth_record_login`.

| Status | Body |
|---|---|
| `200` | `{"access_token": "<jwt>", "token_type": "bearer", "expires_in": 3600, "user": {"user_id": "...", "tenant_id": "...", "role": "student", "full_name": "..."}}` |
| `401 AUTH_INVALID_CREDENTIALS` | Same generic message for every failure cause, including lockout and an inactive user |
| `403 TENANT_INACTIVE` | Tenant suspended (returned only after the password verifies) |
| `422 VALIDATION_ERROR` | Malformed body |

#### 4.5.0b `POST /v1/auth/password` — any authenticated role
Request `{"current_password": "...", "new_password": "..."}` (new: 12–128 chars, ≠ current). The API verifies `current_password` with Argon2 and then calls `app.auth_set_own_password(new_hash, request_id)`. This bumps `token_version`, so all existing tokens are invalidated. Responses: `204`; `401 AUTH_INVALID_CREDENTIALS` (wrong current password); `422`.

#### 4.5.0c `GET /v1/me`
`200`: `{"user_id", "tenant_id", "tenant_slug", "tenant_name", "role", "full_name", "email", "student_profile": {roll_number, department, program, admission_year, graduation_year, cohort_code} | null}`. Protected attributes (`gender`, `social_category`) are **not** returned here.

#### 4.5.1 `POST /v1/submissions` — student
Headers: `Authorization`, optional `Idempotency-Key`, optional `X-Request-ID`.
Multipart fields:

| Field | Type | Required | Rule |
|---|---|---|---|
| `file` | binary | yes | Extension, magic bytes, and size per ING-6/ING-7 |
| `document_type_hint` | string | no | `CredentialType` value |

Response **`202 Accepted`**, header `Location: /v1/jobs/{job_id}`:
```json
{
  "job_id": "c2d9e1f0-7a6b-4c5d-9e8f-1a2b3c4d5e6f",
  "status": "QUEUED",
  "status_url": "/v1/jobs/c2d9e1f0-7a6b-4c5d-9e8f-1a2b3c4d5e6f",
  "sha256": "3a7bd3e2360a3d29eea436fcfb7e44c735d117c42d1c1835420b6b9942dd4f1b",
  "created_at": "2026-12-05T10:02:33.123Z"
}
```

| Status | Code | When |
|---|---|---|
| `202` | — | Accepted (also an idempotent replay with the same key and same content, plus `Idempotent-Replayed: true`) |
| `401` | `AUTH_TOKEN_INVALID` / `AUTH_TOKEN_EXPIRED` | JWT problems or failed revalidation |
| `403` | `FORBIDDEN_ROLE` | Caller is not a student |
| `403` | `TENANT_INACTIVE` | Tenant suspended |
| `409` | `IDEMPOTENCY_KEY_CONFLICT` | Same key, different content |
| `413` | `FILE_TOO_LARGE` | Exceeds `policy.max_file_size_bytes` |
| `415` | `UNSUPPORTED_FILE_TYPE` / `FILE_TYPE_MISMATCH` | Bad extension, or magic bytes ≠ extension |
| `422` | `FILE_EMPTY` / `VALIDATION_ERROR` | 0-byte file; bad form field or header |
| `429` | `QUOTA_EXCEEDED` | Daily per-student limit (`Retry-After` set) |
| `503` | `STORAGE_UNAVAILABLE` / `DATABASE_UNAVAILABLE` | Dependency failure (nothing persisted, or orphan cleaned up) |

> [!NOTE]
> Identical content **without** an `Idempotency-Key` creates a new job (`202`). The worker then deduplicates it to `DUPLICATE_SKIPPED`. The API never rejects duplicates synchronously, because a duplicate is only defined against a `COMPLETED` job, which may not exist yet.

#### 4.5.2 `GET /v1/jobs` — list
Query params: `status` (repeatable `JobStatus`), `student_id` (UUID; students may pass only their own id → else `403 FORBIDDEN_ROLE`), `document_type_hint`, `verification_level`, `error_code`, `created_from`, `created_to` (RFC 3339), `limit`, `cursor`. Order: `created_at DESC, job_id DESC`.
`200`: `{"items": [JobSummary...], "next_cursor": "..."|null}`. Errors: `401`, `403`, `422`.

#### 4.5.3 `GET /v1/jobs/{job_id}` — status polling target
`200`: `JobDetail`. While the status is `QUEUED`/`PROCESSING`, the response includes header `Retry-After: 2` as a polling hint. Clients SHOULD back off from 2 s to 10 s.
Errors: `401`; `404 NOT_FOUND` (missing, other tenant, or another student's job).

Status-dependent fields:

| Status | `extracted_data` | `error` | `canonical_job_id` |
|---|---|---|---|
| `QUEUED` | null | last transient error if `attempt_count > 0` | null |
| `PROCESSING` | null | last transient error if any | null |
| `COMPLETED` | object | null | null |
| `DUPLICATE_SKIPPED` | null | null | set (students: only if their own canonical; else null and `status_detail` message "Duplicate of a previously verified document.") |
| `DEAD_LETTER` | null | object | null |

#### 4.5.4 `GET /v1/jobs/{job_id}/preview-url`
Generates a V4 signed GET URL for the raw object. TTL = `policy.signed_url_ttl_seconds`, with `response-content-disposition=inline; filename="<safe_filename>"` and `response-content-type=<mime_type>`. Writes audit `PREVIEW_URL_ISSUED`.
`200`: `{"url": "https://storage.googleapis.com/...", "expires_at": "2026-12-05T10:07:33Z"}`.
Errors: `401`; `404 NOT_FOUND`; `409 ARTIFACT_UNAVAILABLE` (object deleted by lifecycle); `503 STORAGE_UNAVAILABLE`.

#### 4.5.5 `GET /v1/credentials`
Returns credentials from `COMPLETED` jobs (real-time, from PostgreSQL).
Query: `student_id` (officer/admin; students restricted to self), `verification_level` (default: all), `credential_type`, `limit`, `cursor`.
`200`:
```json
{
  "items": [{
    "job_id": "…", "student": {"user_id": "…", "full_name": "Asha Rao", "roll_number": "21CSE042"},
    "credential_type": "INTERNSHIP_CERTIFICATE", "title": "Software Engineering Intern",
    "issuer_name": "Acme Technologies Pvt Ltd", "issue_date": "2026-07-31",
    "start_date": "2026-05-15", "end_date": "2026-07-31",
    "skills": [{"name": "Python", "name_normalized": "python", "confidence": 0.94}],
    "scores": [], "verification_level": "AUTO_VERIFIED", "holder_name_match": "MATCH",
    "warnings": [], "verified_at": "2026-12-05T10:02:51Z"
  }],
  "next_cursor": null
}
```
Errors: `401`, `403`, `422`.

#### 4.5.6 `POST /v1/jobs/{job_id}/replay` — admin
Request: `{"reason": "Gemini outage 2026-12-05 resolved"}` (`reason` 3–500 chars, required).
Algorithm: RPL-1…RPL-8 (§1.9.4).

| Status | Code | Body / when |
|---|---|---|
| `202` | — | `{"job_id": "...", "status": "QUEUED", "replay_count": 1, "status_url": "/v1/jobs/..."}` |
| `401` | `AUTH_TOKEN_INVALID` | |
| `403` | `FORBIDDEN_ROLE` | Not an admin |
| `404` | `NOT_FOUND` | Not in tenant |
| `409` | `JOB_NOT_REPLAYABLE` | Status ≠ `DEAD_LETTER` (`details.current_status`) |
| `409` | `REPLAY_LIMIT_EXCEEDED` | `replay_count >= policy.max_replays_per_job` |
| `409` | `ARTIFACT_UNAVAILABLE` | Raw object missing |
| `422` | `VALIDATION_ERROR` | Missing or invalid reason |

#### 4.5.7 `POST /v1/jobs:bulk-replay` — admin
Request: `{"job_ids": ["…", "…"], "reason": "…"}` (1–100 unique ids). Each id is processed independently in its own transaction, so there's no all-or-nothing behavior.
`200`:
```json
{ "results": [
  {"job_id": "…", "outcome": "REPLAYED", "replay_count": 1},
  {"job_id": "…", "outcome": "REJECTED", "error_code": "JOB_NOT_REPLAYABLE"},
  {"job_id": "…", "outcome": "REJECTED", "error_code": "NOT_FOUND"}
]}
```
Errors (whole request): `401`, `403 FORBIDDEN_ROLE`, `422`.

#### 4.5.8 Analytics endpoints (officer, admin) — served from BigQuery `marts`

Common rules:
- Every query is issued by `BigQueryAnalyticsQueryService` with `@tenant_id` **bound from the verified JWT**. No method accepts `tenant_id` from the caller. A unit test introspects every SQL template and fails if one lacks `tenant_id = @tenant_id`.
- `QueryJobConfig(maximum_bytes_billed=BQ_MAX_BYTES_BILLED (default 1 GiB), use_query_cache=True, labels={"service": "proofpath-api", "endpoint": "<name>"})`. Timeout 20 s → `503 ANALYTICS_UNAVAILABLE`.
- Every response includes `"data_freshness": "<max(refreshed_at)>"` (null if there is no data).
- Writes audit `ANALYTICS_QUERIED` with `details={endpoint, filters}` (no result data).

**`GET /v1/analytics/shortlists`**

| Param | Type | Rule |
|---|---|---|
| `skills` | comma-separated, 1–10 | Each is normalized (`lower`, trim, collapse whitespace), then resolved via `marts.dim_skills` (canonical or alias match). Inputs not in the curated taxonomy are matched literally against `canonical_skill` and echoed in `uncurated_skills` (never an error, because tenant-observed skills aren't in the global dim). |
| `match` | `all` \| `any` | default `all` |
| `department` | str | optional |
| `graduation_year` | int | optional |
| `min_evidence` | int ≥ 1 | default 1 (per matched skill) |
| `eligible_only` | bool | default false |
| `limit`, `offset` | | |

`200`:
```json
{
  "data_freshness": "2026-12-05T10:00:41Z",
  "resolved_skills": ["python", "sql"],
  "uncurated_skills": [],
  "total": 37,
  "items": [{
    "student_id": "…", "roll_number": "21CSE042", "full_name": "Asha Rao",
    "department": "CSE", "program": "BTECH", "graduation_year": 2027,
    "matched_skills": [
      {"skill": "python", "evidence_count": 3, "max_confidence": 0.96,
       "latest_evidence_date": "2026-07-31", "evidence_job_ids": ["…", "…"]}
    ],
    "student_verified_skill_count": 14, "student_verified_credential_count": 6, "shortlist_eligible": true
  }]
}
```
Sort: `matched_skill_count DESC, sum(evidence_count) DESC, roll_number ASC`. Results never include protected attributes.

**`GET /v1/analytics/skill-gap`** — params: `graduation_year` (optional), `department` (optional), `skill_category` (optional), `min_demand_weight` (float, default 0.0), `limit`, `offset`.
`200`: `{"data_freshness", "total", "cells": [{"department", "graduation_year", "canonical_skill", "skill_category", "cohort_size", "students_with_skill", "coverage_ratio", "demand_weight", "gap_score", "gap_band"}]}`. Sorted by `gap_score DESC`.

**`GET /v1/analytics/fairness`** — params: `graduation_year` (optional), `audit_dimension` (`GENDER`|`SOCIAL_CATEGORY`|`DEPARTMENT`, optional), `metric_name` (optional), `flagged_only` (bool, default false).
`200`: `{"data_freshness", "min_group_size": 5, "dir_threshold": 0.8, "rows": [{"graduation_year", "audit_dimension", "metric_name", "group_value", "group_student_count", "numerator", "denominator", "rate", "reference_group_value", "reference_rate", "disparate_impact_ratio", "parity_flag", "is_suppressed"}]}`. Suppressed rows return `null` for `numerator`, `denominator`, `rate`, and `disparate_impact_ratio`; the API nulls the counts too to prevent re-identification.

**`GET /v1/analytics/naac-nirf-summary`** — params: `academic_year` (required, `^\d{4}-\d{2}$` with consecutive years, for example `2026-27`), `department` (default `ALL`), `format` (`json`|`csv`, default `json`).
- `json` → `200 {"data_freshness", "tenant_name", "aishe_code", "academic_year", "rows": [{"department", "metric_code", "metric_label", "naac_reference", "nirf_reference", "unit", "numerator", "denominator", "metric_value", "evidence_job_count"}]}`
- `csv` → `200 text/csv`, `Content-Disposition: attachment; filename="proofpath_naac_nirf_<slug>_<academic_year>.csv"`. Columns are the `rows` fields in the order above, and the first line is a `# generated_at=...,data_freshness=...` comment. Writes audit `NAAC_NIRF_EXPORTED`.

Analytics errors: `401`; `403 FORBIDDEN_ROLE`; `422 VALIDATION_ERROR`; `503 ANALYTICS_UNAVAILABLE`.

#### 4.5.9 Admin: users

**`GET /v1/admin/users`** — query: `role`, `is_active`, `department`, `graduation_year`, `q` (prefix match on email, name, or roll number), `limit`, `cursor`. `200`: `{"items": [UserAdminView], "next_cursor"}`. `UserAdminView` includes the student profile **and** protected attributes (admin only).

**`POST /v1/admin/users`**
```json
{
  "email": "asha@demo-a.edu.in", "full_name": "Asha Rao", "role": "student",
  "initial_password": "TempPassw0rd!2026",
  "student_profile": {
    "roll_number": "21CSE042", "department": "CSE", "program": "BTECH",
    "admission_year": 2023, "graduation_year": 2027, "cohort_code": "CSE-A",
    "gender": "FEMALE", "social_category": "UNDISCLOSED"
  }
}
```
`student_profile` is required iff `role == "student"` and forbidden otherwise. `gender` and `social_category` are optional and self-declared.
Responses: `201 UserAdminView` (+ audit `USER_CREATED`, without the password); `409 EMAIL_ALREADY_EXISTS`; `409 ROLL_NUMBER_ALREADY_EXISTS`; `422`; `403`.

**`PATCH /v1/admin/users/{user_id}`** — any subset of `{full_name, role, is_active, student_profile, reset_password}`.
- Changing `role`, `is_active`, or `reset_password` increments `token_version`.
- An admin cannot demote or deactivate themselves → `409 SELF_MODIFICATION_FORBIDDEN`.
- The last active admin of a tenant cannot be demoted or deactivated → `409 LAST_ADMIN`.
- Changing role to `student` requires `student_profile`. Changing away from `student` nulls `gender` and `social_category`.

Responses: `200 UserAdminView`; `404`; `409`; `422`. Audit `USER_UPDATED` / `USER_DEACTIVATED` / `USER_REACTIVATED` with `details.changed_fields` (names only, no values).

#### 4.5.10 Admin: policy
**`GET /v1/admin/policy`** → `200 {"effective": TenantPolicy, "overrides": {...}, "platform_caps": {"max_file_size_bytes": 20971520}}`.
**`PUT /v1/admin/policy`** — body: full `TenantPolicy`. The API stores only the keys that differ from the defaults. `200` with the same shape as GET; `422`. Audit `POLICY_UPDATED` with `details.before` and `details.after` (non-sensitive).

#### 4.5.11 Admin: audit logs
**`GET /v1/admin/audit-logs`** — query: `action` (repeatable), `actor_user_id`, `job_id`, `from`, `to`, `limit`, `cursor` (keyset on `occurred_at DESC, audit_id DESC`).
`200`: `{"items": [{"audit_id", "occurred_at", "actor_user_id", "actor_role", "action", "resource_type", "resource_id", "job_id", "request_id", "ip_address", "details"}], "next_cursor"}`.

#### 4.5.12 Health
- `GET /healthz` → `200 {"status": "ok"}` (process liveness only, no dependencies).
- `GET /readyz` → `200 {"status": "ready", "db": "ok"}` after `SELECT 1` within 2 s. Otherwise `503 {"status": "not_ready", "db": "unavailable"}`. Cloud Run startup probe → `/readyz`, liveness probe → `/healthz`.

### 4.6 Internal endpoints (worker service only; Cloud Run IAM-authenticated)

| Method & path | Invoker (Cloud Run IAM) | Body | Responses |
|---|---|---|---|
| `POST /internal/worker/consume` | `sa-pubsub-push` | `PubSubPushEnvelope` (SubmissionEvent) | `200` ack, `503` nack (§1.9.2) |
| `POST /internal/worker/dlq` | `sa-pubsub-push` | `PubSubPushEnvelope` (DeadLetterEvent or SubmissionEvent) | `200` ack, `503` nack (§1.9.3) |
| `POST /internal/maintenance/sweep` | `sa-scheduler` | `{}` | `200 {"republished": n, "reexported": n, "by_reason": {...}}`; `503` if the DB is unavailable |
| `POST /internal/exports/student-profiles` | `sa-scheduler` | `{"snapshot_date": "YYYY-MM-DD" (optional, default today UTC)}` | `200 {"tenants": n, "students": n}`; `503` |

Defense in depth: in addition to Cloud Run IAM, the worker validates `envelope.subscription` (push routes) and requires header `X-CloudScheduler: true` with the expected `User-Agent: Google-Cloud-Scheduler` (scheduler routes). These checks catch misrouting, not forgery; Cloud Run IAM is the security boundary.

### 4.7 API error code registry

| HTTP | `code` | Meaning |
|---|---|---|
| 401 | `AUTH_INVALID_CREDENTIALS` | Login failed (generic) |
| 401 | `AUTH_TOKEN_INVALID` | Bad signature/claims, revoked (`token_version`), inactive user, role drift |
| 401 | `AUTH_TOKEN_EXPIRED` | `exp` passed |
| 403 | `FORBIDDEN_ROLE` | Role not allowed for the route or parameter |
| 403 | `TENANT_INACTIVE` | Tenant `SUSPENDED` |
| 404 | `NOT_FOUND` | Missing or invisible under RLS |
| 409 | `IDEMPOTENCY_KEY_CONFLICT` | Key reused with different content |
| 409 | `JOB_NOT_REPLAYABLE` | Replay of a non-`DEAD_LETTER` job |
| 409 | `REPLAY_LIMIT_EXCEEDED` | Replay cap reached |
| 409 | `ARTIFACT_UNAVAILABLE` | Raw object no longer exists |
| 409 | `EMAIL_ALREADY_EXISTS` / `ROLL_NUMBER_ALREADY_EXISTS` | Unique conflicts |
| 409 | `SELF_MODIFICATION_FORBIDDEN` / `LAST_ADMIN` | Admin safety rails |
| 413 | `FILE_TOO_LARGE` | Size limit |
| 415 | `UNSUPPORTED_FILE_TYPE` / `FILE_TYPE_MISMATCH` | Type checks |
| 422 | `VALIDATION_ERROR` / `FILE_EMPTY` | Input validation |
| 429 | `QUOTA_EXCEEDED` | Daily upload quota |
| 500 | `INTERNAL_ERROR` | Unhandled (logged with stack trace; message generic) |
| 503 | `DATABASE_UNAVAILABLE` / `STORAGE_UNAVAILABLE` / `ANALYTICS_UNAVAILABLE` | Dependency outage |

---

## 5. BigQuery Raw Schema & dbt Core Medallion Spec

### 5.1 Datasets (location `asia-south1`)

| Dataset | Owner | Contents | Writers | Readers |
|---|---|---|---|---|
| `raw` | Terraform (tables + schema) | `verification_events`, `student_profile_snapshots`, `tenant_snapshots` | `sa-worker` | `sa-dbt` |
| `seeds` | dbt | `skill_aliases`, `skill_taxonomy`, `skill_demand`, `tenant_access_groups` | `sa-dbt` | `sa-dbt` |
| `staging` | dbt | `stg_*` | `sa-dbt` | `sa-dbt` |
| `intermediate` | dbt | `int_*` | `sa-dbt` | `sa-dbt` |
| `marts` | dbt | `mart_*`, `dim_skills` | `sa-dbt` | `sa-dbt`, `sa-api`, Looker Studio viewers (row access policies) |

Dev targets prefix datasets with `dbt_<user>_` (for example `dbt_asha_staging`). CI uses `dbt_ci_<run_id>_*` and drops them afterwards.

### 5.2 `raw.verification_events` (one row per terminal transition)

```sql
CREATE TABLE `${project_id}.raw.verification_events` (
  event_id                   STRING    NOT NULL OPTIONS(description="uuid5(NS, job_id:terminal_status:replay_count); dedup key"),
  event_type                 STRING    NOT NULL OPTIONS(description="'job.terminal' in v1"),
  event_schema_version       STRING    NOT NULL OPTIONS(description="'1.0'"),
  event_ts                   TIMESTAMP NOT NULL OPTIONS(description="= jobs.terminal_at"),
  ingested_at                TIMESTAMP NOT NULL OPTIONS(description="set by worker at insert time (UTC)"),
  tenant_id                  STRING    NOT NULL,
  job_id                     STRING    NOT NULL,
  student_id                 STRING    NOT NULL,
  terminal_status            STRING    NOT NULL OPTIONS(description="COMPLETED | DUPLICATE_SKIPPED | DEAD_LETTER"),
  canonical_job_id           STRING,
  is_cross_student_duplicate BOOL      NOT NULL,
  sha256                     STRING    NOT NULL,
  mime_type                  STRING    NOT NULL,
  file_size_bytes            INT64     NOT NULL,
  page_count                 INT64,
  document_type_hint         STRING,
  attempt_count              INT64     NOT NULL,
  replay_count               INT64     NOT NULL,
  submitted_at               TIMESTAMP NOT NULL,
  processing_started_at      TIMESTAMP,
  processing_duration_ms     INT64     OPTIONS(description="terminal_at - processing_started_at"),
  error_code                 STRING,
  error_retryable            BOOL,
  extraction_method          STRING,
  llm_model                  STRING,
  prompt_version             STRING,
  llm_input_tokens           INT64,
  llm_output_tokens          INT64,
  verification_level         STRING,
  extraction_schema_version  STRING,
  extracted_data             JSON      OPTIONS(description="ExtractedCredential v1.0 minus holder_name; NULL unless COMPLETED")
)
PARTITION BY DATE(event_ts)
CLUSTER BY tenant_id, terminal_status, student_id
OPTIONS (
  description = "ProofPath terminal job events (append-only, at-least-once; dedup on event_id downstream)",
  require_partition_filter = FALSE
);
```

Producer rules (worker, `proofpath.analytics.events.build_verification_event_row`):
- `event_id = uuid5(uuid5(NAMESPACE_URL, "urn:proofpath:verification-events"), f"{job_id}:{terminal_status}:{replay_count}")`. It is deterministic, so any re-export produces the same id.
- Insert with `client.insert_rows_json(table, [row], row_ids=[event_id])`. BigQuery's best-effort `insertId` dedup handles the common case, and staging dedup guarantees correctness.
- `extracted_data` is sent as a **serialized JSON string** (the streaming API requires this for JSON columns). `holder_name` is **removed** before export (data minimization). `holder_name_match` is kept.
- Row-level errors returned by `insert_rows_json` are treated as failures (`ANALYTICS_EXPORT_FAILED`).

### 5.3 `raw.student_profile_snapshots` and `raw.tenant_snapshots`

```sql
CREATE TABLE `${project_id}.raw.student_profile_snapshots` (
  snapshot_date    DATE      NOT NULL,
  snapshot_ts      TIMESTAMP NOT NULL,
  tenant_id        STRING    NOT NULL,
  student_id       STRING    NOT NULL,
  roll_number      STRING    NOT NULL,
  full_name        STRING    NOT NULL,
  email            STRING    NOT NULL,
  department       STRING    NOT NULL,
  program          STRING    NOT NULL,
  admission_year   INT64,
  graduation_year  INT64     NOT NULL,
  cohort_code      STRING,
  gender           STRING,          -- sensitive; NULL = not collected
  social_category  STRING,          -- sensitive; NULL = not collected
  is_active        BOOL      NOT NULL,
  created_at       TIMESTAMP NOT NULL
)
PARTITION BY snapshot_date
CLUSTER BY tenant_id, student_id
OPTIONS (partition_expiration_days = 400);

CREATE TABLE `${project_id}.raw.tenant_snapshots` (
  snapshot_ts  TIMESTAMP NOT NULL,
  tenant_id    STRING    NOT NULL,
  slug         STRING    NOT NULL,
  name         STRING    NOT NULL,
  aishe_code   STRING,
  status       STRING    NOT NULL
);
```

Export job (`POST /internal/exports/student-profiles`, every 6 h):
1. `app.maint_list_tenants()` returns all tenants.
2. For each tenant, read `role='student'` users in a system-context transaction.
3. **One** load job per run: `load_table_from_json(rows, "raw.student_profile_snapshots$YYYYMMDD", WRITE_TRUNCATE)`. This is idempotent per day, and a single load across all tenants avoids partition clobbering.
4. Tenants: one load job into `raw.tenant_snapshots` with `WRITE_TRUNCATE`.

Load jobs are free, unlike streaming. Beyond about 100k students, write NDJSON to GCS and load from there instead.

### 5.4 dbt project layout and configuration

```
analytics/
├── dbt_project.yml
├── packages.yml                     # dbt-labs/dbt_utils (pinned minor)
├── profiles/profiles.yml            # targets: dev, ci, prod (method: oauth -> ADC)
├── macros/
│   ├── generate_schema_name.sql
│   ├── academic_year.sql
│   ├── normalize_skill.sql
│   └── apply_row_access_policies.sql
├── seeds/
│   ├── skill_aliases.csv            # alias,canonical_skill
│   ├── skill_taxonomy.csv           # canonical_skill,skill_category,is_technical
│   ├── skill_demand.csv             # canonical_skill,demand_weight
│   └── tenant_access_groups.csv     # tenant_id,google_group  (Looker Studio RAP; Phase 5)
├── models/
│   ├── staging/      _sources.yml, _staging.yml, stg_verification_events.sql, stg_student_profiles.sql, stg_tenants.sql
│   ├── intermediate/ _intermediate.yml, int_job_terminal_state.sql, int_credentials_resolved.sql,
│   │                 int_credential_skills.sql, int_students_enriched.sql, int_student_submission_stats.sql
│   └── marts/        _marts.yml, dim_skills.sql, mart_verified_shortlists.sql, mart_skill_gap_heatmap.sql,
│                     mart_fairness_audit.sql, mart_naac_nirf_summary.sql
├── tests/            singular tests (section 5.9)
└── unit_tests/       (declared inside _*.yml as `unit_tests:`)
```

`dbt_project.yml` (normative excerpt):
```yaml
name: proofpath
profile: proofpath
config-version: 2
require-dbt-version: [">=1.8.0", "<2.0.0"]

vars:
  shortlist_min_verified_skills: 3
  fairness_min_group_size: 5
  fairness_dir_threshold: 0.8
  gap_band_critical: 0.6
  gap_band_high: 0.4
  gap_band_moderate: 0.2
  profile_snapshot_lookback_days: 14
  staging_incremental_lookback_hours: 3

seeds:
  proofpath:
    +schema: seeds
    skill_aliases:   {+column_types: {alias: string, canonical_skill: string}}
    skill_taxonomy:  {+column_types: {canonical_skill: string, skill_category: string, is_technical: bool}}
    skill_demand:    {+column_types: {canonical_skill: string, demand_weight: float64}}

models:
  proofpath:
    staging:      {+schema: staging,      +materialized: view}
    intermediate: {+schema: intermediate, +materialized: table}
    marts:
      +schema: marts
      +materialized: table
      +contract: {enforced: true}
      +post-hook: ["{{ apply_row_access_policies(this) }}"]
```

`macros/generate_schema_name.sql`:
```sql
{% macro generate_schema_name(custom_schema_name, node) -%}
  {%- if custom_schema_name is none -%}{{ target.schema }}
  {%- elif target.name == 'prod' -%}{{ custom_schema_name | trim }}
  {%- else -%}{{ target.schema }}_{{ custom_schema_name | trim }}
  {%- endif -%}
{%- endmacro %}
```

`macros/academic_year.sql` (India: July 1 → June 30):
```sql
{% macro academic_year(d) -%}
  case
    when extract(month from {{ d }}) >= 7
      then concat(cast(extract(year from {{ d }}) as string), '-',
                  lpad(cast(mod(extract(year from {{ d }}) + 1, 100) as string), 2, '0'))
    else concat(cast(extract(year from {{ d }}) - 1 as string), '-',
                lpad(cast(mod(extract(year from {{ d }}), 100) as string), 2, '0'))
  end
{%- endmacro %}
```

`macros/normalize_skill.sql`: `regexp_replace(trim(lower({{ s }})), r'\s+', ' ')`.

**Seed content rules.** `skill_aliases.alias` and `canonical_skill` are already normalized (lowercase, single spaces). Every `skill_aliases.canonical_skill` must exist in `skill_taxonomy` (enforced by a `relationships` test). Initial seeds ship with ≥ 150 taxonomy skills, ≥ 300 aliases (for example `py → python`, `reactjs → react`, `ml → machine learning`, `gcp → google cloud`), and `skill_demand` for ≥ 60 skills. `skill_category` values: `PROGRAMMING_LANGUAGE`, `FRAMEWORK`, `CLOUD`, `DATA`, `AI_ML`, `DEVOPS`, `SECURITY`, `TOOL`, `DOMAIN`, `SOFT_SKILL`.

### 5.5 Sources and staging layer

`_sources.yml`:
```yaml
sources:
  - name: raw
    schema: raw
    tables:
      - name: verification_events
        loaded_at_field: ingested_at
        freshness: {warn_after: {count: 24, period: hour}, error_after: {count: 72, period: hour}}
      - name: student_profile_snapshots
        loaded_at_field: snapshot_ts
        freshness: {warn_after: {count: 12, period: hour}, error_after: {count: 48, period: hour}}
      - name: tenant_snapshots
        loaded_at_field: snapshot_ts
```

**`stg_verification_events`**: incremental merge. Grain: one row per `event_id`. Purpose: 1:1 typed, deduplicated, JSON-flattened copy of raw.

```sql
{{ config(materialized='incremental', unique_key='event_id', incremental_strategy='merge',
          partition_by={'field': 'event_date', 'data_type': 'date', 'granularity': 'day'},
          cluster_by=['tenant_id', 'terminal_status', 'job_id'], on_schema_change='append_new_columns') }}
with src as (
  select * from {{ source('raw', 'verification_events') }}
  {% if is_incremental() %}
  where ingested_at > (select timestamp_sub(max(ingested_at),
                         interval {{ var('staging_incremental_lookback_hours') }} hour) from {{ this }})
  {% endif %}
  qualify row_number() over (partition by event_id order by ingested_at) = 1
)
select
  event_id, event_type, event_schema_version, event_ts, date(event_ts) as event_date, ingested_at,
  tenant_id, job_id, student_id, terminal_status, canonical_job_id, is_cross_student_duplicate,
  sha256, mime_type, file_size_bytes, page_count, document_type_hint, attempt_count, replay_count,
  submitted_at, processing_started_at, processing_duration_ms, error_code, error_retryable,
  extraction_method, llm_model, prompt_version, llm_input_tokens, llm_output_tokens,
  verification_level, extraction_schema_version,
  json_value(extracted_data, '$.credential_type')                              as credential_type,
  json_value(extracted_data, '$.title')                                        as credential_title,
  json_value(extracted_data, '$.holder_name_match')                            as holder_name_match,
  json_value(extracted_data, '$.issuer_name')                                  as issuer_name,
  json_value(extracted_data, '$.issuer_name_normalized')                       as issuer_name_normalized,
  safe_cast(json_value(extracted_data, '$.issue_date')  as date)               as issue_date,
  safe_cast(json_value(extracted_data, '$.start_date')  as date)               as start_date,
  safe_cast(json_value(extracted_data, '$.end_date')    as date)               as end_date,
  safe_cast(json_value(extracted_data, '$.expiry_date') as date)               as expiry_date,
  safe_cast(json_value(extracted_data, '$.overall_confidence') as float64)     as overall_confidence,
  array(select json_value(w) from unnest(json_query_array(extracted_data, '$.warnings')) w) as warnings,
  array(select as struct
          json_value(s, '$.name')                                as name,
          json_value(s, '$.name_normalized')                     as name_normalized,
          safe_cast(json_value(s, '$.confidence') as float64)    as confidence
        from unnest(json_query_array(extracted_data, '$.skills')) s)            as skills
from src
```

| Column | Type | Tests |
|---|---|---|
| `event_id` | STRING | `not_null`, `unique` |
| `tenant_id`, `job_id`, `student_id`, `sha256` | STRING | `not_null` |
| `event_ts`, `event_date`, `ingested_at`, `submitted_at` | TIMESTAMP/DATE | `not_null` |
| `terminal_status` | STRING | `not_null`, `accepted_values: [COMPLETED, DUPLICATE_SKIPPED, DEAD_LETTER]` |
| `event_schema_version` | STRING | `accepted_values: ['1.0']` |
| `verification_level` | STRING | `accepted_values: [AUTO_VERIFIED, NEEDS_REVIEW, SELF_DECLARED]` (nulls allowed) |
| `credential_type` | STRING | `accepted_values: [INTERNSHIP_CERTIFICATE, COMPETITION_AWARD, COURSE_CERTIFICATION, ACADEMIC_TRANSCRIPT, RESUME, OTHER]` |
| `mime_type` | STRING | `accepted_values: [application/pdf, image/png, image/jpeg]` |
| `overall_confidence` | FLOAT64 | `dbt_utils.accepted_range: {min_value: 0, max_value: 1}` |
| `attempt_count`, `replay_count`, `file_size_bytes` | INT64 | `not_null` |
| model-level | | `dbt_utils.expression_is_true: "terminal_status != 'COMPLETED' or (verification_level is not null and credential_type is not null)"`; `dbt_utils.expression_is_true: "terminal_status != 'DUPLICATE_SKIPPED' or canonical_job_id is not null"` |

**`stg_student_profiles`** (view). Grain `(tenant_id, student_id)`: the latest row within `profile_snapshot_lookback_days`. Columns are identical to raw minus `snapshot_date`, plus `gender_group = coalesce(gender, 'UNDISCLOSED')` and `social_category_group = coalesce(social_category, 'UNDISCLOSED')`. Tests: `not_null` on keys, `roll_number`, `department`, `graduation_year`; `dbt_utils.unique_combination_of_columns: [tenant_id, student_id]`; `accepted_values` on `gender_group` `[FEMALE, MALE, NON_BINARY, UNDISCLOSED]` and on `social_category_group` `[GEN, EWS, OBC, SC, ST, UNDISCLOSED]`.

**`stg_tenants`** (view). Grain `tenant_id` (latest `snapshot_ts`). Tests: `tenant_id` `unique`/`not_null`; `status` `accepted_values: [ACTIVE, SUSPENDED]`.

### 5.6 Intermediate layer (entity resolution, skill normalization, cohort enrichment)

| Model | Grain | Logic | Key tests |
|---|---|---|---|
| `int_job_terminal_state` | `(tenant_id, job_id)` | Latest terminal event per job: `qualify row_number() over (partition by tenant_id, job_id order by replay_count desc, event_ts desc, ingested_at desc) = 1`. Replays supersede earlier `DEAD_LETTER` events. | `unique_combination_of_columns [tenant_id, job_id]` |
| `int_credentials_resolved` | `(tenant_id, credential_entity_key)` | **Entity resolution** of semantically identical credentials uploaded as different files (for example a scan and a PDF). Input: `COMPLETED` jobs. `credential_entity_key = to_hex(sha256(concat(tenant_id,'|',student_id,'|',credential_type,'|',coalesce(issuer_name_normalized,''),'|',{{ normalize_skill('credential_title') }},'|',coalesce(cast(coalesce(issue_date,end_date) as string),''))))`. Entity verification level is the best across members (`AUTO_VERIFIED` > `NEEDS_REVIEW` > `SELF_DECLARED`). The canonical member is the earliest `event_ts` among best-level members. Output: the canonical job's columns, plus `resolved_job_ids ARRAY<STRING>` (all members, sorted), `member_count`, and `credential_academic_year = {{ academic_year("coalesce(issue_date, end_date, date(event_ts, 'Asia/Kolkata'))") }}`. | `unique` on `credential_entity_key`; `not_null` on `tenant_id`, `student_id`, `canonical_job_id`, `verification_level`, `credential_academic_year`; `expression_is_true: member_count >= 1` |
| `int_credential_skills` | `(tenant_id, credential_entity_key, canonical_skill)` | Unnest the canonical member's `skills`. `n = normalize_skill(name_normalized)`. Then `left join seeds.skill_aliases on alias = n`; `canonical_skill = coalesce(alias.canonical_skill, n)`; `left join seeds.skill_taxonomy`; `skill_category = coalesce(category, 'UNCATEGORIZED')`; `is_taxonomy_match`. When several raw skills collapse to one canonical skill, keep `max(confidence)`. | `unique_combination_of_columns`; `skill_category` accepted values (10 categories + `UNCATEGORIZED`); `confidence` in [0, 1] |
| `int_students_enriched` | `(tenant_id, student_id)` | **Cohort enrichment**: `stg_student_profiles` ⨝ `stg_tenants`. Adds `cohort_key = concat(department, '-', cast(graduation_year as string))`, `tenant_name`, `aishe_code`. | `unique_combination_of_columns`; `relationships` → `stg_tenants.tenant_id` |
| `int_student_submission_stats` | `(tenant_id, student_id)` | From `int_job_terminal_state`: `jobs_terminal_total`, `completed_jobs`, `auto_verified_jobs`, `needs_review_jobs`, `self_declared_jobs`, `dead_letter_jobs`, `duplicate_jobs`, `cross_student_duplicate_jobs`. Also `verification_denominator` = jobs with `terminal_status in ('COMPLETED','DEAD_LETTER')` whose `coalesce(credential_type, document_type_hint, 'OTHER') != 'RESUME'`, and `verification_numerator` = those with `verification_level = 'AUTO_VERIFIED'`. | `expression_is_true: verification_numerator <= verification_denominator` |

Late-arriving dimension: events for students not yet in a profile snapshot are excluded from marts by inner joins until the next snapshot (≤ 6 h). Singular test `warn_events_without_profiles` (severity `warn`) reports how many there are.

### 5.7 Marts (all `contract.enforced: true`, materialized `table`)

> [!NOTE]
> BigQuery enforces `not_null` constraints. `primary_key` constraints are declared as unenforced metadata (`warn_unenforced: false`), so uniqueness is guaranteed by dbt `unique` tests.

#### 5.7.1 `marts.dim_skills`
Grain: `canonical_skill` (global curated taxonomy only; tenant-observed skills are **not** included, to avoid cross-tenant leakage).

| Column | Type | Constraints | Tests |
|---|---|---|---|
| `canonical_skill` | string | not_null, primary_key | `unique` |
| `skill_category` | string | not_null | `accepted_values` (10 categories) |
| `is_technical` | bool | not_null | |
| `aliases` | array\<string\> | | |
| `demand_weight` | float64 | not_null | `accepted_range [0, 1]` (0 when not in `skill_demand`) |
| `refreshed_at` | timestamp | not_null | |

#### 5.7.2 `marts.mart_verified_shortlists`
Grain: `(tenant_id, student_id, canonical_skill)`. Only `AUTO_VERIFIED` credential entities, only `is_active` students, **no protected attributes**.

Contract YAML (normative; the other marts follow the same format):
```yaml
models:
  - name: mart_verified_shortlists
    config:
      contract: {enforced: true}
      cluster_by: [tenant_id, canonical_skill, graduation_year]
    constraints:
      - type: primary_key
        columns: [shortlist_row_id]
        warn_unenforced: false
    columns:
      - {name: shortlist_row_id, data_type: string, constraints: [{type: not_null}], data_tests: [unique]}
      - {name: tenant_id, data_type: string, constraints: [{type: not_null}],
         data_tests: [{relationships: {to: ref('int_students_enriched'), field: tenant_id}}]}
      - {name: student_id, data_type: string, constraints: [{type: not_null}]}
      - {name: roll_number, data_type: string, constraints: [{type: not_null}]}
      - {name: full_name, data_type: string, constraints: [{type: not_null}]}
      - {name: department, data_type: string, constraints: [{type: not_null}]}
      - {name: program, data_type: string, constraints: [{type: not_null}]}
      - {name: graduation_year, data_type: int64, constraints: [{type: not_null}]}
      - {name: cohort_code, data_type: string}
      - {name: canonical_skill, data_type: string, constraints: [{type: not_null}]}
      - {name: skill_category, data_type: string, constraints: [{type: not_null}],
         data_tests: [{accepted_values: {values: [PROGRAMMING_LANGUAGE, FRAMEWORK, CLOUD, DATA, AI_ML, DEVOPS,
                                                  SECURITY, TOOL, DOMAIN, SOFT_SKILL, UNCATEGORIZED]}}]}
      - {name: evidence_count, data_type: int64, constraints: [{type: not_null}],
         data_tests: [{dbt_utils.accepted_range: {min_value: 1}}]}
      - {name: evidence_job_ids, data_type: array<string>}
      - {name: evidence_credential_types, data_type: array<string>}
      - {name: max_skill_confidence, data_type: float64, constraints: [{type: not_null}],
         data_tests: [{dbt_utils.accepted_range: {min_value: 0, max_value: 1}}]}
      - {name: latest_evidence_date, data_type: date}
      - {name: student_verified_skill_count, data_type: int64, constraints: [{type: not_null}]}
      - {name: student_verified_credential_count, data_type: int64, constraints: [{type: not_null}]}
      - {name: shortlist_eligible, data_type: bool, constraints: [{type: not_null}]}
      - {name: refreshed_at, data_type: timestamp, constraints: [{type: not_null}]}
    data_tests:
      - dbt_utils.unique_combination_of_columns: {combination_of_columns: [tenant_id, student_id, canonical_skill]}
```
Definitions:
- `shortlist_row_id = to_hex(md5(concat(tenant_id,'|',student_id,'|',canonical_skill)))`.
- `evidence_job_ids` holds canonical job ids of the contributing credential entities. Officers use these with `/v1/jobs/{id}/preview-url`.
- `latest_evidence_date = max(coalesce(issue_date, end_date))`.
- `shortlist_eligible = student_verified_skill_count >= var('shortlist_min_verified_skills')`.
- `refreshed_at = current_timestamp()`.

#### 5.7.3 `marts.mart_skill_gap_heatmap`
Grain: `(tenant_id, graduation_year, department, canonical_skill)`. The skill universe per cohort is the skills in `skill_demand` (weight > 0) **∪** skills with verified evidence in that cohort. This makes zero-coverage demanded skills show up as gaps.

| Column | Type | Constraints | Tests / definition |
|---|---|---|---|
| `heatmap_cell_id` | string | not_null, PK | `unique`; md5 of the grain |
| `tenant_id` | string | not_null | |
| `graduation_year` | int64 | not_null | |
| `department` | string | not_null | |
| `canonical_skill` | string | not_null | |
| `skill_category` | string | not_null | accepted values (11) |
| `cohort_size` | int64 | not_null | active students in the cohort; `accepted_range min 1` |
| `students_with_skill` | int64 | not_null | distinct students with AUTO_VERIFIED evidence; `expression_is_true: students_with_skill <= cohort_size` |
| `coverage_ratio` | float64 | not_null | `students_with_skill / cohort_size`; range [0, 1] |
| `demand_weight` | float64 | not_null | from `dim_skills`; range [0, 1] |
| `gap_score` | float64 | not_null | `demand_weight * (1 - coverage_ratio)`; range [0, 1] |
| `gap_band` | string | not_null | `NOT_DEMANDED` if `demand_weight = 0`; else `CRITICAL` (≥ 0.6), `HIGH` (≥ 0.4), `MODERATE` (≥ 0.2), `LOW`. `accepted_values: [CRITICAL, HIGH, MODERATE, LOW, NOT_DEMANDED]` |
| `refreshed_at` | timestamp | not_null | |

Model test: `unique_combination_of_columns [tenant_id, graduation_year, department, canonical_skill]`.

#### 5.7.4 `marts.mart_fairness_audit`
Grain: `(tenant_id, graduation_year, audit_dimension, metric_name, group_value)`.

| Column | Type | Constraints | Tests / definition |
|---|---|---|---|
| `fairness_row_id` | string | not_null, PK | `unique` |
| `tenant_id` | string | not_null | |
| `graduation_year` | int64 | not_null | |
| `audit_dimension` | string | not_null | `accepted_values: [GENDER, SOCIAL_CATEGORY, DEPARTMENT]` |
| `metric_name` | string | not_null | `accepted_values: [VERIFICATION_SUCCESS_RATE, SHORTLIST_ELIGIBILITY_RATE]` |
| `group_value` | string | not_null | gender/social values incl. `UNDISCLOSED`; department codes |
| `group_student_count` | int64 | not_null | distinct active students in the group |
| `numerator` | int64 | | null when suppressed |
| `denominator` | int64 | | null when suppressed |
| `rate` | float64 | | `numerator/denominator`; null when suppressed; range [0, 1] |
| `reference_group_value` | string | | group with max `rate` among non-suppressed, non-`UNDISCLOSED` groups in the same (tenant, year, dimension, metric) |
| `reference_rate` | float64 | | |
| `disparate_impact_ratio` | float64 | | `rate / reference_rate`; null if suppressed or `reference_rate` is 0/null; range [0, 1] |
| `parity_flag` | string | not_null | `INSUFFICIENT_DATA` if suppressed or DIR is null; `REVIEW` if DIR < `var('fairness_dir_threshold')` (0.8, the four-fifths rule); else `OK`. `accepted_values: [OK, REVIEW, INSUFFICIENT_DATA]` |
| `is_suppressed` | bool | not_null | `group_student_count < var('fairness_min_group_size')` or `denominator = 0` |
| `min_group_size` | int64 | not_null | echo of var |
| `refreshed_at` | timestamp | not_null | |

Metric definitions:
- **VERIFICATION_SUCCESS_RATE**: Σ`verification_numerator` / Σ`verification_denominator` over the group's students (`int_student_submission_stats`). This measures whether the pipeline verifies documents at equal rates across groups, for example scanned-document handling not disadvantaging some cohorts.
- **SHORTLIST_ELIGIBILITY_RATE**: count of students with `shortlist_eligible` / `group_student_count`. "Selection" parity of the shortlist gate.

Model tests: `unique_combination_of_columns` on the grain; singular test `assert_fairness_suppressed_rows_are_null`.

#### 5.7.5 `marts.mart_naac_nirf_summary`
Grain: `(tenant_id, academic_year, department, metric_code)`. `department = 'ALL'` is the institution roll-up. Academic years = those present in `int_credentials_resolved.credential_academic_year` ∪ the current academic year.

Enrolment in academic year `Y` (start year `s`): `graduation_year > s AND coalesce(admission_year, graduation_year - 4) <= s`. Credential counts use `credential_academic_year = Y` and **AUTO_VERIFIED** entities only.

| Column | Type | Constraints | Tests |
|---|---|---|---|
| `summary_row_id` | string | not_null, PK | `unique` |
| `tenant_id` | string | not_null | |
| `tenant_name` | string | not_null | |
| `aishe_code` | string | | |
| `academic_year` | string | not_null | `dbt_utils.expression_is_true: regexp_contains(academic_year, r'^\d{4}-\d{2}$')` |
| `department` | string | not_null | |
| `metric_code` | string | not_null | `accepted_values` (table below) |
| `metric_label` | string | not_null | |
| `naac_reference` | string | | |
| `nirf_reference` | string | | |
| `unit` | string | not_null | `accepted_values: [COUNT, PERCENT]` |
| `numerator` | int64 | | |
| `denominator` | int64 | | |
| `metric_value` | numeric | | null only when `is_suppressed`; `PERCENT` rows in [0, 100] |
| `is_suppressed` | bool | not_null | |
| `evidence_job_count` | int64 | not_null | number of canonical jobs backing the metric (0 for enrolment metrics) |
| `refreshed_at` | timestamp | not_null | |

Metric catalogue:

| `metric_code` | Unit | Numerator / value | Denominator | `naac_reference` (indicative) | `nirf_reference` (indicative) |
|---|---|---|---|---|---|
| `ENROLLED_STUDENTS` | COUNT | enrolled students | — | context | context |
| `STUDENTS_WITH_VERIFIED_INTERNSHIP` | COUNT | distinct students with `INTERNSHIP_CERTIFICATE` | — | Criterion 1 — Curricular Aspects: internships / field projects | — |
| `PCT_STUDENTS_WITH_VERIFIED_INTERNSHIP` | PERCENT | as above | enrolled | Criterion 1 — internships / field projects | — |
| `VERIFIED_COMPETITION_AWARDS` | COUNT | `COMPETITION_AWARD` entities | — | Criterion 5 — Student Support & Progression: awards / medals | — |
| `STUDENTS_WITH_VERIFIED_AWARD` | COUNT | distinct students with `COMPETITION_AWARD` | — | Criterion 5 — awards / medals | — |
| `STUDENTS_WITH_VERIFIED_CERTIFICATION` | COUNT | distinct students with `COURSE_CERTIFICATION` | — | Criteria 1/5 — value-added & capability-enhancement courses | — |
| `PCT_STUDENTS_WITH_VERIFIED_CERTIFICATION` | PERCENT | as above | enrolled | Criteria 1/5 | — |
| `VERIFIED_CREDENTIALS_TOTAL` | COUNT | all AUTO_VERIFIED entities | — | supporting evidence | — |
| `PCT_FEMALE_ENROLLED` | PERCENT | enrolled with `gender = 'FEMALE'` | enrolled | — | OI — Outreach & Inclusivity: women diversity |
| `NEEDS_REVIEW_CREDENTIALS` | COUNT | `NEEDS_REVIEW` entities | — | internal data quality | — |
| `DEAD_LETTER_SUBMISSIONS` | COUNT | jobs whose latest state is `DEAD_LETTER` | — | internal data quality | — |

Suppression: `PCT_FEMALE_ENROLLED` is suppressed (`metric_value = NULL`, `is_suppressed = true`) when enrolled < `fairness_min_group_size`.

> [!WARNING]
> NAAC/NIRF references are **indicative mappings** that help institutions assemble evidence. Frameworks and metric numbering change between cycles, so the institution's IQAC must validate them against the current manual. NIRF Graduation Outcomes (placements, median salary) are **not** produced in v1 because offer-letter ingestion is out of scope.

### 5.8 Row access policies for Looker Studio (Phase 5)

`apply_row_access_policies(this)` runs as a post-hook on every mart, because `CREATE OR REPLACE TABLE` drops existing policies:
```sql
-- 1. Platform principals keep full access (required: once ANY policy exists, uncovered principals see zero rows)
CREATE OR REPLACE ROW ACCESS POLICY rap_platform ON {{ this }}
  GRANT TO ("serviceAccount:sa-api@<project>.iam.gserviceaccount.com",
            "serviceAccount:sa-dbt@<project>.iam.gserviceaccount.com")
  FILTER USING (TRUE);
-- 2. One policy per row of seeds.tenant_access_groups
CREATE OR REPLACE ROW ACCESS POLICY rap_tenant_<short_id> ON {{ this }}
  GRANT TO ("group:<google_group>")
  FILTER USING (tenant_id = "<tenant_id>");
```
`dim_skills` (no `tenant_id`) gets only `rap_platform` plus a `FILTER USING (TRUE)` policy for all listed groups. Looker Studio data sources MUST use **viewer's credentials**.

> [!NOTE]
> **OLAP isolation trade-off (documented).** The API path to BigQuery is tenant-scoped by a mandatory bound `@tenant_id` parameter, the template test in §4.5.8, and a dedicated read-only `sa-api`. A per-request database-enforced equivalent of PostgreSQL RLS isn't available in BigQuery for a single service principal. The human/BI path (Looker Studio) *is* database-enforced via row access policies.

### 5.9 dbt tests summary and execution

**Generic tests:** `not_null`, `unique`, `accepted_values`, `relationships`, and `dbt_utils.{unique_combination_of_columns, accepted_range, expression_is_true}`, as declared above.

**Singular tests (`analytics/tests/`):**

| Test | Asserts | Severity |
|---|---|---|
| `assert_shortlists_only_auto_verified.sql` | Every element of `evidence_job_ids` is a canonical job of an `AUTO_VERIFIED` entity | error |
| `assert_no_cross_tenant_evidence.sql` | Every evidence job belongs to the row's `tenant_id` | error |
| `assert_no_protected_attributes_in_shortlists.sql` | `marts.INFORMATION_SCHEMA.COLUMNS` for `mart_verified_shortlists` contains no `gender`, `social_category`, or `email` | error |
| `assert_fairness_suppressed_rows_are_null.sql` | `is_suppressed` ⇒ `rate`, `numerator`, `denominator`, `disparate_impact_ratio` are NULL | error |
| `assert_naac_percent_bounds.sql` | `unit='PERCENT'` ⇒ `metric_value` between 0 and 100, or suppressed | error |
| `assert_resume_never_counted.sql` | No `RESUME` entity contributes to shortlists, heatmap, or NAAC counts | error |
| `warn_events_without_profiles.sql` | Count of terminal events whose student is missing from `int_students_enriched` | warn |

**Unit tests (dbt ≥ 1.8 `unit_tests:`):** `academic_year` boundaries (2026-06-30 → `2025-26`, 2026-07-01 → `2026-27`); alias normalization (`"  ReactJS "` → `react`); `gap_band` thresholds; DIR/flag computation, including suppression and a zero reference rate; and replay supersession in `int_job_terminal_state`.

**Execution:**
- Prod: Cloud Run Job `proofpath-dbt`, triggered hourly by Cloud Scheduler. It runs `dbt deps && dbt source freshness --target prod || true && dbt build --target prod`. A non-zero exit fails the execution and fires an alert (§6.8).
- Weekly (Sunday 02:00 IST): `dbt build --target prod --full-refresh --select stg_verification_events+` to absorb very-late re-exports beyond the 3 h incremental lookback.
- CI: `dbt deps && dbt parse && dbt build --target ci` on PRs touching `analytics/` (main-branch repository only, because it needs GCP credentials), followed by dataset teardown.


---

## 6. GCP Infrastructure & Security Design (Terraform + IAM)

### 6.1 Terraform layout, state, and cost posture

All GCP resources are managed by Terraform (`>= 1.8`, `hashicorp/google >= 5.40`) in `infra/terraform/`. Manual console edits are forbidden outside initial bootstrap.

```
infra/terraform/
├── bootstrap/                 # One-time local apply: enables core APIs, creates tfstate GCS bucket + WIF pool
│   ├── main.tf
│   └── outputs.tf
├── modules/
│   ├── project_services/      # google_project_service + google_project_service_identity (pubsub, sqladmin, run)
│   ├── iam/                   # Custom service accounts + least-privilege bindings
│   ├── storage/               # Raw artifacts bucket + lifecycle + IAM
│   ├── pubsub/                # Topics, push/pull subscriptions, DLQ service-agent bindings
│   ├── sql/                   # Cloud SQL PostgreSQL 16 + backups + flags + owner user
│   ├── secrets/               # Secret Manager containers + IAM accessors (secret payloads set out-of-band)
│   ├── bigquery/              # raw/seeds/staging/intermediate/marts datasets + raw table schemas + IAM
│   ├── cloud_run/             # api, worker, ui services + migrate, dbt jobs
│   ├── scheduler/             # sweep, profile-export, dbt-hourly, dbt-weekly schedules
│   └── observability/         # Log-based metrics, notification channels, alert policies
└── envs/
    ├── dev/                   # backend "gcs" { prefix = "envs/dev" }, dev.tfvars
    └── prod/                  # backend "gcs" { prefix = "envs/prod" }, prod.tfvars
```

**Enabled Google APIs (`project_services`):**
`run.googleapis.com`, `sqladmin.googleapis.com`, `pubsub.googleapis.com`, `storage.googleapis.com`, `bigquery.googleapis.com`, `secretmanager.googleapis.com`, `cloudscheduler.googleapis.com`, `artifactregistry.googleapis.com`, `aiplatform.googleapis.com`, `iam.googleapis.com`, `iamcredentials.googleapis.com`, `monitoring.googleapis.com`, `logging.googleapis.com`.

**Region & cost posture (`asia-south1`, Mumbai):**
- Every regional resource (Cloud Run, Cloud SQL, GCS, BigQuery datasets, Artifact Registry, Cloud Scheduler) MUST reside in `asia-south1` to avoid cross-region egress fees and minimize student/officer latency in India.
- **No VPC Connector in `dev`:** Cloud Run connects to Cloud SQL over the built-in Cloud SQL Auth Proxy integration (`/cloudsql/<connection_name>`, encrypted TLS 1.3 with IAM authorization `roles/cloudsql.client`) and reaches Google APIs over Google's internal network, avoiding the ~$7–15/month idle cost of a Serverless VPC Access connector. `prod` MAY attach Direct VPC Egress with Private Services Access if organizational policy forbids public-IP Cloud SQL.
- **Scale-to-zero:** `min_instance_count = 0` on `proofpath-api`, `proofpath-worker`, and `proofpath-ui` in `dev` (`min_instance_count = 1` optional on `proofpath-api` during active placement drives).
- **Idle database pause:** Cloud SQL `db-f1-micro` (~$9/month continuous) supports `activation_policy = "NEVER"` (`make gcp-pause` / `make gcp-resume`), dropping compute charges to **$0/hour** while preserving the 10 GB SSD volume (~$1.70/month) when not actively demoing.
- **Artifact Registry cleanup policy:** retain the 10 most recent tagged images per repository (`proofpath-app`, `proofpath-dbt`) and delete untagged manifests older than 7 days.

### 6.2 Service accounts & least-privilege IAM matrix

The default Compute Engine service account (`<project_number>-compute@developer.gserviceaccount.com`) MUST NOT be used by any workload. Terraform creates eight dedicated, single-purpose service accounts:

| Service Account ID | Attached To | Granted Roles & Exact Resource Scope |
|---|---|---|
| `sa-api` | Cloud Run `proofpath-api` | • **Project:** `roles/cloudsql.client`, `roles/bigquery.jobUser`<br>• **GCS `${project_id}-proofpath-raw`:** `roles/storage.objectCreator`, `roles/storage.objectViewer` *(deliberately no `storage.objects.delete`: raw proofs are immutable once uploaded; `ING-10` swallows `403` on best-effort orphan delete in GCP)*<br>• **Self (`sa-api`):** `roles/iam.serviceAccountTokenCreator` *(required for keyless IAM `signBlob` V4 signed URLs)*<br>• **Pub/Sub `proof-submissions`:** `roles/pubsub.publisher`<br>• **BigQuery `marts` dataset:** `roles/bigquery.dataViewer` *(cannot read `raw`, `staging`, or `intermediate`)*<br>• **Secrets:** `roles/secretmanager.secretAccessor` on `proofpath-db-app-password` and `proofpath-jwt-signing-keys` only |
| `sa-worker` | Cloud Run `proofpath-worker` | • **Project:** `roles/cloudsql.client`, `roles/aiplatform.user` *(Vertex AI Gemini)*, `roles/bigquery.jobUser`<br>• **GCS `${project_id}-proofpath-raw`:** `roles/storage.objectViewer` *(read-only)*<br>• **Pub/Sub `proof-submissions`:** `roles/pubsub.publisher` *(sweeper republish)*<br>• **Pub/Sub `proof-submissions-dlq`:** `roles/pubsub.publisher` *(W-P/W-0 `DeadLetterEvent`)*<br>• **BigQuery `raw` dataset:** `roles/bigquery.dataEditor` *(stream `verification_events` + load snapshots; no access to `marts`)*<br>• **Secrets:** `roles/secretmanager.secretAccessor` on `proofpath-db-worker-password` only |
| `sa-ui` | Cloud Run `proofpath-ui` | • **Zero data-plane roles.** Calls `proofpath-api` over HTTPS using user-supplied credentials (`POST /v1/auth/token`). |
| `sa-migrate` | Cloud Run Job `proofpath-migrate` | • **Project:** `roles/cloudsql.client`<br>• **Secrets:** `roles/secretmanager.secretAccessor` on `proofpath-db-owner-password`, `proofpath-db-app-password`, `proofpath-db-worker-password` |
| `sa-dbt` | Cloud Run Job `proofpath-dbt` | • **Project:** `roles/bigquery.jobUser`<br>• **BigQuery `raw` dataset:** `roles/bigquery.dataViewer`<br>• **BigQuery `seeds`, `staging`, `intermediate`, `marts` datasets:** `roles/bigquery.dataOwner` *(required for `CREATE OR REPLACE TABLE` and `CREATE ROW ACCESS POLICY`)* |
| `sa-pubsub-push` | Pub/Sub push subscriptions | • **Cloud Run `proofpath-worker`:** `roles/run.invoker` |
| `sa-scheduler` | Cloud Scheduler jobs | • **Cloud Run `proofpath-worker`:** `roles/run.invoker`<br>• **Cloud Run Job `proofpath-dbt`:** `roles/run.invoker` *(permits `:run` execution trigger)* |
| `sa-ci` | GitHub Actions (via WIF) | • **Artifact Registry repos:** `roles/artifactregistry.writer`<br>• **Cloud Run services & jobs:** `roles/run.developer`<br>• **Service accounts (`sa-api`, `sa-worker`, `sa-ui`, `sa-migrate`, `sa-dbt`):** `roles/iam.serviceAccountUser` *(scoped per-SA, never project-wide)* |

> [!IMPORTANT]
> **Pub/Sub Service-Agent IAM for Native Dead-Lettering & OIDC Push.**
> When `proof-submissions-worker-push` exhausts `max_delivery_attempts = 10`, Google Cloud's managed Pub/Sub service agent (`service-<PROJECT_NUMBER>@gcp-sa-pubsub.iam.gserviceaccount.com`) forwards the message to `proof-submissions-dlq` and removes it from the source subscription. **If either DLQ role is missing, Pub/Sub silently fails to dead-letter and retries messages forever.** Terraform MUST materialize the service identity first and bind all three roles below before creating subscriptions:

```hcl
resource "google_project_service_identity" "pubsub_agent" {
  provider = google-beta
  project  = var.project_id
  service  = "pubsub.googleapis.com"
}

# 1. Mint OIDC tokens as sa-pubsub-push when pushing to proofpath-worker
resource "google_service_account_iam_member" "pubsub_token_creator" {
  service_account_id = google_service_account.pubsub_push.name
  role               = "roles/iam.serviceAccountTokenCreator"
  member             = "serviceAccount:${google_project_service_identity.pubsub_agent.email}"
}

# 2. Publish exhausted messages onto proof-submissions-dlq
resource "google_pubsub_topic_iam_member" "pubsub_dlq_publisher" {
  topic  = google_pubsub_topic.submissions_dlq.name
  role   = "roles/pubsub.publisher"
  member = "serviceAccount:${google_project_service_identity.pubsub_agent.email}"
}

# 3. Acknowledge/dequeue forwarded messages from proof-submissions-worker-push
resource "google_pubsub_subscription_iam_member" "pubsub_source_subscriber" {
  subscription = google_pubsub_subscription.worker_push.name
  role         = "roles/pubsub.subscriber"
  member       = "serviceAccount:${google_project_service_identity.pubsub_agent.email}"
}
```

### 6.3 Cloud Storage (GCS) layout, security, and signed URLs

**Bucket:** `${var.project_id}-proofpath-raw` (`location = "ASIA-SOUTH1"`, `storage_class = "STANDARD"`).

**Object key layout:**
```
gs://${project_id}-proofpath-raw/{tenant_id}/{YYYY}/{MM}/{DD}/{job_id}_{safe_filename}
```
- `{YYYY}/{MM}/{DD}` uses the **UTC** date at upload time (`ING-9`).
- Every write sets precondition `if_generation_match = 0` so an existing object can never be overwritten.
- Custom object metadata set at upload: `tenant-id`, `job-id`, `sha256`, `uploaded-by`.

**Security & lifecycle configuration:**
- `uniform_bucket_level_access = true` (disables legacy per-object ACLs).
- `public_access_prevention = "enforced"` (blocks `allUsers` / `allAuthenticatedUsers`).
- `soft_delete_policy { retention_duration_seconds = 604800 }` (7-day recovery against accidental bucket/object ops).
- `versioning { enabled = false }` (objects are write-once; `job_id` UUID prefix guarantees uniqueness).
- **Lifecycle rules:**
  1. `age = 90` days → `SetStorageClass` to `NEARLINE`.
  2. `age = 365` days → `SetStorageClass` to `COLDLINE`.
  3. `age = var.raw_retention_days` (default `1825` days = 5 years, covering a full NAAC 5-year accreditation cycle) → `Delete`.
  4. `AbortIncompleteMultipartUpload` after `age = 1` day.

**Keyless V4 Signed URLs on Cloud Run (`GET /v1/jobs/{job_id}/preview-url`):**
`sa-api` has **no** JSON private key file. `GcsBlobStorage.signed_get_url()` refreshes Application Default Credentials (`google.auth.default()`) and passes `service_account_email=sa_api_email` and `access_token=creds.token` to `blob.generate_signed_url(version="v4", expiration=timedelta(seconds=ttl), method="GET", response_disposition=..., response_type=...)`, invoking the IAM Credentials `signBlob` API under `roles/iam.serviceAccountTokenCreator`.

### 6.4 Cloud Pub/Sub topics, subscriptions, and timeout alignment

**Timeout invariant (MUST hold across config and Terraform):**
$$\text{GEMINI\_TIMEOUT (60 s)} < \text{PROCESSING\_BUDGET (240 s)} < \text{Pub/Sub ack\_deadline (300 s)} < \text{Cloud Run timeout (330 s)} < \text{DB lease (360 s)}$$

Why this exact ordering matters:
1. A slow extraction times out inside Python at **240 s** (`PROCESSING_DEADLINE_EXCEEDED`), commits the `QUEUED` retry state cleanly, and returns `503` well before Pub/Sub gives up on the HTTP push at **300 s**.
2. Cloud Run never severs the HTTP connection (`330 s`) before Pub/Sub's push deadline (`300 s`).
3. Even if a worker container freezes or OOMs without responding, Pub/Sub waits at least **300 s** + `minimum_backoff` (**10 s**); if a redelivery arrives between 310 s and 360 s, step `W-4` returns `503` immediately while the old lease expires at **360 s**, preventing split-brain writes.

| Resource | Name | Key Terraform Settings |
|---|---|---|
| Topic | `proof-submissions` | `message_retention_duration = "604800s"` (7 days) |
| Topic | `proof-submissions-dlq` | `message_retention_duration = "604800s"` (7 days) |
| Push Sub | `proof-submissions-worker-push` | Topic: `proof-submissions`<br>`push_endpoint = "${worker_url}/internal/worker/consume"`<br>`oidc_token { service_account_email = sa_pubsub_push, audience = worker_url }`<br>`ack_deadline_seconds = 300`<br>`message_retention_duration = "604800s"`<br>`retry_policy { minimum_backoff = "10s", maximum_backoff = "600s" }`<br>`dead_letter_policy { dead_letter_topic = submissions_dlq.id, max_delivery_attempts = 10 }`<br>`expiration_policy { ttl = "" }` *(never auto-expire subscription when idle)* |
| Push Sub | `proof-submissions-dlq-reconciler` | Topic: `proof-submissions-dlq`<br>`push_endpoint = "${worker_url}/internal/worker/dlq"`<br>`oidc_token { service_account_email = sa_pubsub_push, audience = worker_url }`<br>`ack_deadline_seconds = 60`<br>`retry_policy { minimum_backoff = "10s", maximum_backoff = "600s" }`<br>*No `dead_letter_policy`* (prevents DLQ loops; retries up to 7 days)<br>`expiration_policy { ttl = "" }` |
| Pull Sub | `proof-submissions-dlq-archive` | Topic: `proof-submissions-dlq`<br>`ack_deadline_seconds = 60`, `retain_acked_messages = true`, `message_retention_duration = "604800s"`, `expiration_policy { ttl = "" }` *(forensic pull inspection without racing the reconciler)* |

> [!TIP]
> Setting `expiration_policy { ttl = "" }` on all three subscriptions is mandatory: Google Cloud Pub/Sub deletes subscriptions after 31 days of inactivity by default, which would break an idle portfolio deployment.

### 6.5 Cloud Run services, jobs, and Cloud Scheduler

#### 6.5.1 Cloud Run resource specifications (`google_cloud_run_v2_service` / `google_cloud_run_v2_job`)

| Unit | Kind | CPU / Mem | Scaling (`dev` / `prod`) | Concurrency | Timeout | Ingress & Auth | Cloud SQL Mount |
|---|---|---|---|---|---|---|---|
| `proofpath-api` | Service | 1 vCPU / 512 MiB | `0..4` / `1..4` | `20` | `60s` | `INGRESS_TRAFFIC_ALL`; `allUsers` has `roles/run.invoker` (JWT enforced in app) | Yes |
| `proofpath-worker` | Service | 1 vCPU / 1 GiB | `0..3` / `0..3` | `4` | `330s` | `INGRESS_TRAFFIC_ALL` *(required for Pub/Sub & Scheduler without VPC)*; IAM invoker = `sa-pubsub-push`, `sa-scheduler` **only** | Yes |
| `proofpath-ui` | Service | 1 vCPU / 512 MiB | `0..2` / `0..2` | `40` | `60s` | `INGRESS_TRAFFIC_ALL`; `allUsers` has `roles/run.invoker` | No |
| `proofpath-migrate` | Job | 1 vCPU / 512 MiB | `task_count=1`, `max_retries=1` | — | `300s` | Triggered by CI (`sa-ci`) | Yes |
| `proofpath-dbt` | Job | 1 vCPU / 1 GiB | `task_count=1`, `max_retries=1` | — | `900s` | Triggered by `sa-scheduler` / `sa-ci` | No |

Additional Cloud Run rules:
- `cpu_idle = true` (CPU throttled outside request handling) on all three services: safe because neither API nor worker spawns background threads after returning an HTTP response.
- Execution environment: `EXECUTION_ENVIRONMENT_GEN2`.
- Startup probe on `api` and `worker`: HTTP `GET /readyz`, `initial_delay_seconds = 2`, `period_seconds = 5`, `failure_threshold = 6`, `timeout_seconds = 3`. Liveness probe: `GET /healthz`, `period_seconds = 30`.

#### 6.5.2 Cloud Scheduler jobs (`asia-south1`)

| Job Name | Cron | Timezone | Target | Auth Mechanism |
|---|---|---|---|---|
| `proofpath-sweep` | `*/5 * * * *` | `UTC` | `POST ${worker_url}/internal/maintenance/sweep` | OIDC token (`sa-scheduler`, `audience = worker_url`) |
| `proofpath-export-profiles` | `15 */6 * * *` | `UTC` | `POST ${worker_url}/internal/exports/student-profiles` | OIDC token (`sa-scheduler`, `audience = worker_url`) |
| `proofpath-dbt-hourly` | `5 * * * *` | `UTC` | `POST https://asia-south1-run.googleapis.com/v2/projects/${project_id}/locations/asia-south1/jobs/proofpath-dbt:run` | **OAuth token** (`sa-scheduler`, `scope = "https://www.googleapis.com/auth/cloud-platform"`) |
| `proofpath-dbt-weekly-refresh` | `0 2 * * 0` | `Asia/Kolkata` | Same `:run` endpoint with body overrides `{"overrides":{"containerOverrides":[{"args":["build","--target","prod","--full-refresh","--select","stg_verification_events+"]}]}}` | **OAuth token** (`sa-scheduler`, `cloud-platform` scope) |

> [!NOTE]
> Invoking a Cloud Run **Service** URL uses an **OIDC** ID token, whereas invoking the Cloud Run Admin v2 `:run` endpoint for a Cloud Run **Job** calls a `*.googleapis.com` API and therefore MUST use an **OAuth** access token.

### 6.6 Cloud SQL (PostgreSQL 16) & Secret Manager

**Cloud SQL (`google_sql_database_instance.main`):**
- `database_version = "POSTGRES_16"`, `region = "asia-south1"`.
- Tier: `db-f1-micro` in `dev` (`availability_type = "ZONAL"`), `db-g1-small` in `prod` (`availability_type = "REGIONAL"` optional).
- Storage: `disk_type = "PD_SSD"`, `disk_size = 10`, `disk_autoresize = true`, `disk_autoresize_limit = 50`.
- Backups: `backup_configuration { enabled = true, start_time = "21:30", point_in_time_recovery_enabled = var.enable_pitr, transaction_log_retention_days = 7 }` (`21:30 UTC` = `03:00 IST`).
- Network: `ipv4_enabled = true`, `authorized_networks = []` (zero authorized IP CIDRs — all connections MUST authenticate via Cloud SQL Auth Proxy IAM), `ssl_mode = "ENCRYPTED_ONLY"`.
- Database flags: `max_connections = 25` (`db-f1-micro`), `log_checkpoints = "on"`, `log_lock_waits = "on"`, `log_temp_files = "0"`, `cloudsql.iam_authentication = "off"` (password auth via Secret Manager keeps role semantics identical between Docker Compose and Cloud SQL).
- Built-in SQL user managed by Terraform: `proofpath_owner` only. `proofpath_app` and `proofpath_worker` are created by `python -m proofpath.cli db-bootstrap` (§2.2) so they never inherit `cloudsqlsuperuser`.

**Secret Manager inventory:**

| Secret ID | Format | Consumers | Rotation Procedure |
|---|---|---|---|
| `proofpath-jwt-signing-keys` | JSON `{"current_kid":"k2026a","keys":{"k2026a":"<b64-32B>"}}` | `sa-api` | 1. Add new key under `keys`, keep `current_kid` old, deploy API.<br>2. Flip `current_kid` to new key, deploy API.<br>3. After 2× `JWT_ACCESS_TTL_SECONDS`, remove old key. |
| `proofpath-db-owner-password` | UTF-8 random ≥ 32 chars | `sa-migrate` | Update Cloud SQL `proofpath_owner` password + add secret version. |
| `proofpath-db-app-password` | UTF-8 random ≥ 32 chars | `sa-api`, `sa-migrate` | Add secret version → run `proofpath-migrate` (`db-bootstrap` runs `ALTER ROLE ... PASSWORD`) → deploy new `proofpath-api` revision. |
| `proofpath-db-worker-password` | UTF-8 random ≥ 32 chars | `sa-worker`, `sa-migrate` | Same flow for `proofpath_worker` and `proofpath-worker`. |

Terraform creates `google_secret_manager_secret` containers with `replication { user_managed { replicas { location = "asia-south1" } } }` and IAM bindings, **never** `google_secret_manager_secret_version` with sensitive values in Terraform state. Secret versions are populated once via `scripts/init_secrets.sh` (`gcloud secrets versions add ... --data-file=-`) and referenced by pinned version number (`var.secret_versions`) on Cloud Run.

### 6.7 CI/CD pipeline (GitHub Actions + Workload Identity Federation)

- **Zero long-lived GCP JSON keys in GitHub Secrets.** Authentication uses `google-github-actions/auth@v2` against a Workload Identity Pool (`proofpath-github-pool`) and OIDC Provider (`https://token.actions.githubusercontent.com`) with `attribute_condition = "assertion.repository == '${var.github_repo}'"`. Push/deploy permissions additionally check `assertion.ref == 'refs/heads/main'` via GitHub Protected Environments.
- **`.github/workflows/ci.yml` (every PR and push):**
  1. `uv sync --frozen`
  2. `ruff check .` & `ruff format --check .`
  3. `mypy src/proofpath` (strict mode on `contracts/`, `ports/`, `db/`) + `lint-imports` (architecture boundary enforcement)
  4. `python -m proofpath.cli export-schemas --check` & OpenAPI snapshot diff check (`contracts/openapi.json`)
  5. `pytest tests/unit tests/rls tests/integration` (against `postgres:16-alpine` service container)
  6. Docker Compose full-stack smoke & chaos E2E (`tests/e2e`, with Pub/Sub emulator + `local-pusher` + `FakeExtractor`)
  7. `dbt deps && dbt parse` (and `dbt build --target ci` when WIF credentials are available on same-repo PRs touching `analytics/`)
- **`.github/workflows/deploy.yml` (push to `main` or manual tag):**
  1. Build `proofpath-app:${GITHUB_SHA}` and `proofpath-dbt:${GITHUB_SHA}` once; push to `asia-south1-docker.pkg.dev/${PROJECT_ID}/proofpath/...` and capture immutable `@sha256:...` digests.
  2. Update & execute `proofpath-migrate` Cloud Run Job (`--wait`); abort pipeline on non-zero exit.
  3. **Deploy `proofpath-worker` first** (§3.8 consumer-before-producer rule) by digest.
  4. Deploy `proofpath-api` by digest.
  5. Deploy `proofpath-ui` by digest.
  6. Update `proofpath-dbt` Cloud Run Job image digest and trigger a validation run.
  7. Run `scripts/smoke_test.py` against `proofpath-api` (`/healthz`, `/readyz`, synthetic auth check).

### 6.8 Cloud Logging, metrics, and monitoring alerts

**Structured logging contract (`proofpath/observability/logging.py`):**
Every service logs single-line JSON to `stdout` (ingested automatically by Cloud Logging):
```json
{
  "severity": "INFO",
  "message": "Job completed",
  "timestamp": "2026-12-05T10:02:51.004Z",
  "logging.googleapis.com/trace": "projects/proofpath-prod/traces/4bf92f3577b34da6a3ce929d0e0e4736",
  "service": "proofpath-worker",
  "event_code": "JOB_COMPLETED",
  "request_id": "req_01JEXAMPLE7Q2",
  "tenant_id": "6a1e2b7c-1d2e-4f3a-8b9c-0d1e2f3a4b5c",
  "job_id": "c2d9e1f0-7a6b-4c5d-9e8f-1a2b3c4d5e6f",
  "attempt_count": 1,
  "duration_ms": 3412
}
```
**Redaction rule (MUST):** Logs MUST NEVER contain JWTs, passwords, `Authorization` headers, raw document text, `evidence_snippet`, `holder_name`, student `email`, `gender`, or `social_category`.

**Log-based counter metrics (`google_logging_metric`):**
1. `proofpath/dlq_transitions` — `jsonPayload.event_code="JOB_DEAD_LETTERED"` (labels: `error_code`, `source`).
2. `proofpath/dlq_orphan_messages` — `jsonPayload.event_code="DLQ_ORPHAN_MESSAGE"`.
3. `proofpath/analytics_export_failures` — `jsonPayload.event_code="ANALYTICS_EXPORT_FAILED"`.
4. `proofpath/security_events` — `jsonPayload.event_code=~"^SECURITY_"` or PostgreSQL `insufficient_privilege` from `proofpath_app`/`proofpath_worker`.

**Cloud Monitoring alert policies (`google_monitoring_alert_policy`):**

| Alert ID | Metric / Condition | Window & Threshold | Severity | Runbook Action |
|---|---|---|---|---|
| `ALT-01` | `logging.googleapis.com/user/proofpath/dlq_transitions` rate | `>= 1` in 5 min (any permanent/exhausted DLQ) | WARNING (`>= 10` in 5 min: CRITICAL) | Inspect Admin Ops Console → Dead Letters; replay if transient (`error_retryable=true`). |
| `ALT-02` | `pubsub.googleapis.com/subscription/num_undelivered_messages` on `proof-submissions-dlq-reconciler` | `> 0` sustained for 10 min | CRITICAL | DLQ reconciler is failing to record dead letters in DB; check `proofpath-worker` logs & Cloud SQL health. |
| `ALT-03` | `pubsub.googleapis.com/subscription/oldest_unacked_message_age` on `proof-submissions-worker-push` | `> 900s` (15 min) for 5 min | WARNING | Queue backlog growing or Gemini 429 saturation; check worker scaling and Vertex AI quotas. |
| `ALT-04` | `run.googleapis.com/request_count` (`response_code_class="5xx"`) / total on `proofpath-api` | `> 2%` over 5 min (min 20 reqs) | CRITICAL | Check API error logs, Cloud SQL connectivity, and GCS availability. |
| `ALT-05` | `run.googleapis.com/request_latencies` p95 on `proofpath-api` | `> 1500 ms` over 10 min | WARNING | Verify synchronous upload path isn't blocked on slow DB pool or GCS stalls. |
| `ALT-06` | `cloudsql.googleapis.com/database/postgresql/num_backends` | `> 20` sustained for 5 min (`db-f1-micro` cap = 25) | WARNING | Connection pool near ceiling (§2.9); check leaked sessions or upgrade to `db-g1-small`. |
| `ALT-07` | `run.googleapis.com/job/completed_execution_count` (`result="failed"`) on `proofpath-dbt` or `proofpath-migrate` | `>= 1` failed execution | CRITICAL | Inspect dbt test failure / contract violation or migration error in Cloud Logging. |
| `ALT-08` | `logging.googleapis.com/user/proofpath/security_events` | `>= 1` in 1 min | CRITICAL | Unexpected Pub/Sub subscription caller or DB privilege violation; audit immediately. |

---

## 7. 5-Phase Incremental Build Roadmap

Downstream coding agents MUST execute these five phases sequentially. **No phase may start until every Definition of Done (DoD) item of the preceding phase passes in CI.** Each phase leaves the repository buildable, green, and runnable via `docker compose up`.

```mermaid
flowchart LR
  P1["Phase 1: Multi-Tenant OLTP Core, RLS & Async Ingestion"] --> P2["Phase 2: Idempotent Worker, Gemini Extraction, DLQ & Replay"]
  P2 --> P3["Phase 3: BigQuery Raw + dbt Medallion + Analytics API"]
  P3 --> P4["Phase 4: Thin Role-Based Streamlit UI & Looker Studio"]
  P4 --> P5["Phase 5: Terraform GCP Infra, WIF CI/CD & Production Hardening"]
```

### 7.1 Phase 1 — Multi-Tenant OLTP Core, PostgreSQL RLS & Async Ingestion

**Scope In:**
- Repository skeleton (Appendix A), `pyproject.toml` + `uv.lock`, Ruff, `mypy`, `lint-imports`, `Dockerfile` (`proofpath-app`), and `docker-compose.yml` (`postgres`, `pubsub`, `pubsub-init`, `api`).
- All Pydantic v2 contracts in `proofpath/contracts/` (§3.1–§3.6) + JSON Schema exporter (`contracts/jsonschema/*.json`).
- Database bootstrap CLI (`db-bootstrap`, `create-tenant`, `seed-demo`), Alembic `0001_initial` verbatim (§2.3, §2.5–§2.8), `tenant_session` / `system_session` context managers (§2.4), and startup role safety check (§2.2).
- Auth (`POST /v1/auth/token`, `POST /v1/auth/password`, `GET /v1/me`), Admin endpoints (`/v1/admin/users`, `/v1/admin/policy`, `/v1/admin/audit-logs`), Ingestion (`POST /v1/submissions` steps ING-1…ING-12), Job read/preview (`GET /v1/jobs`, `GET /v1/jobs/{job_id}`, `GET /v1/jobs/{job_id}/preview-url`, `GET /v1/credentials`), and `/healthz` + `/readyz`.
- Port interfaces (`BlobStorage`, `EventPublisher`) with `LocalBlobStorage`, `GcsBlobStorage`, `PubSubPublisher`, and `InMemoryPublisher`.

**Scope Out (deferred):** Worker consumption, Gemini calls, replay endpoints, BigQuery/dbt, `/v1/analytics/*`, Streamlit UI, Terraform.

**Definition of Done (Phase 1):**
- [ ] `alembic upgrade head` succeeds from an empty PostgreSQL 16 database; startup check confirms `proofpath_app` is `NOSUPERUSER NOBYPASSRLS` and not a member of `proofpath_owner`.
- [ ] **Adversarial RLS test suite (`tests/rls/`) passes 100%:**
  - Unset session context returns `0` rows on `SELECT` and raises RLS violation on `INSERT`/`UPDATE` across `tenants`, `users`, `jobs`, `audit_logs`.
  - Tenant A student/officer/admin querying Tenant B `user_id`/`job_id` receives `0` rows (`404 NOT_FOUND` via API).
  - Student 1 querying Student 2's `job_id` within the same tenant receives `404 NOT_FOUND`.
  - `UPDATE` and `DELETE` on `app.audit_logs` fail with `insufficient_privilege` for all roles including `proofpath_owner` (trigger).
  - Illegal status transition (`QUEUED -> COMPLETED`) fails at the DB trigger `trg_jobs_guard`.
- [ ] `POST /v1/submissions` streams a valid PDF, writes the artifact, inserts `QUEUED` job + `SUBMISSION_CREATED` audit row, publishes a valid `SubmissionEvent` v1.0 to the Pub/Sub emulator, sets `published_at`, and returns `202 Accepted` in `< 300 ms` locally.
- [ ] Rejections verified by integration tests: wrong role (`403`), bad magic bytes (`415 FILE_TYPE_MISMATCH`), oversized stream (`413`), 0-byte file (`422 FILE_EMPTY`), daily quota (`429`), reused `Idempotency-Key` with same payload (`202` + `Idempotent-Replayed: true`) vs different payload (`409 IDEMPOTENCY_KEY_CONFLICT`).
- [ ] OpenAPI snapshot (`contracts/openapi.json`) and JSON Schema snapshots committed and verified in CI.

---

### 7.2 Phase 2 — Idempotent Extraction Worker, Gemini Structured Outputs, Retries, DLQ & Replay

**Scope In:**
- `proofpath-worker` FastAPI app (`/internal/worker/consume`, `/internal/worker/dlq`, `/internal/maintenance/sweep`) + `local-pusher` emulator bridge in `docker-compose.yml` (§1.10).
- Preflight (`pypdf[crypto]` text/encryption/page-limit checks, §1.9.6), `GeminiExtractor` (`google-genai` Structured Outputs, prompt `extract_credential_v1.md`, §3.4), deterministic `FakeExtractor`, normalization rules V1–V18 (§3.6), and error classifier (§3.7).
- Worker state-machine implementation (`W-0`…`W-P`), lease tokens, `(tenant_id, sha256)` partial-unique-index deduplication (including race recovery on `uq_jobs_completed_sha`), `JsonlAnalyticsSink` + `NullAnalyticsSink` for W-6.
- Admin replay endpoints (`POST /v1/jobs/{job_id}/replay`, `POST /v1/jobs:bulk-replay`, §1.9.4).

**Scope Out (deferred):** Real BigQuery sink/queries, dbt models, Streamlit UI, Terraform.

**Definition of Done (Phase 2):**
- [ ] Happy path E2E (Docker Compose): uploading text PDF, scanned PDF, and PNG transitions `QUEUED -> PROCESSING -> COMPLETED`, populates `extracted_data` + `verification_level` (`AUTO_VERIFIED` / `NEEDS_REVIEW` / `SELF_DECLARED`), writes audit entries, and emits deterministic `VerificationEventRow` JSONL records.
- [ ] **Deduplication & concurrency tests pass:**
  - Uploading the same certificate after a `COMPLETED` job transitions to `DUPLICATE_SKIPPED` with `canonical_job_id` set (`is_cross_student_duplicate=true` when uploaded by a second student, without leaking `canonical_job_id` in the student response).
  - Two concurrent worker deliveries of identical `(tenant_id, sha256)` uploads result in **exactly one** `COMPLETED` row and **one** `DUPLICATE_SKIPPED` row (verified via barrier synchronization on `uq_jobs_completed_sha`).
  - Redelivering a message for an already-terminal job returns `200` without re-calling the extractor or creating duplicate audit rows.
- [ ] **Failure, DLQ & Replay chaos tests pass:**
  - Encrypted PDF → immediate `DEAD_LETTER` (`PDF_ENCRYPTED`, `attempt_count=1`), `DeadLetterEvent` on `proof-submissions-dlq`, `200` ack.
  - Corrupt PDF → immediate `DEAD_LETTER` (`PDF_CORRUPT`), `200` ack.
  - Simulated Gemini `429`/`503` → returns `503` for attempts 1–4 (`status='QUEUED'`, `JOB_RETRY_SCHEDULED`), then transitions to `DEAD_LETTER` (`LLM_RATE_LIMITED`, `error_retryable=true`) on attempt 5 and acks `200`.
  - Native Pub/Sub exhaustion (worker forced to return `503` before DB claim across 10 deliveries in `local-pusher`) → forwarded to DLQ → `/internal/worker/dlq` marks job `DEAD_LETTER` (`DELIVERY_ATTEMPTS_EXHAUSTED`).
  - `POST /v1/jobs/{id}/replay` returns `403` for student/officer, `409 JOB_NOT_REPLAYABLE` for `COMPLETED`/`QUEUED` jobs, and `202` for `DEAD_LETTER` jobs (incrementing `replay_count`, resetting `attempt_count=0`, and succeeding once transient fault is cleared).
  - Sweeper recovers a job inserted with `published_at = NULL` and a job with an expired `PROCESSING` lease.

---

### 7.3 Phase 3 — OLAP Analytics Warehouse (BigQuery Raw + dbt Core Medallion + Analytics API)

**Scope In:**
- `BigQueryAnalyticsSink` (`insert_rows_json` with deterministic `uuid5` `insertId`, plus `POST /internal/exports/student-profiles` load jobs for `student_profile_snapshots` and `tenant_snapshots`, §5.2–§5.3) + `StubAnalyticsQueryService` for offline local runs.
- Complete dbt project in `analytics/` (`dbt-bigquery >= 1.8`): seeds (`skill_aliases.csv`, `skill_taxonomy.csv`, `skill_demand.csv`, `tenant_access_groups.csv`), macros, `staging`, `intermediate`, and `marts` (`dim_skills`, `mart_verified_shortlists`, `mart_skill_gap_heatmap`, `mart_fairness_audit`, `mart_naac_nirf_summary`) with `contract.enforced: true`, generic tests, singular tests, and `unit_tests` (§5.4–§5.9), plus `Dockerfile.dbt`.
- `BigQueryAnalyticsQueryService` + `/v1/analytics/shortlists`, `/v1/analytics/skill-gap`, `/v1/analytics/fairness`, `/v1/analytics/naac-nirf-summary` (`json` and `csv`).

**Scope Out (deferred):** Streamlit UI, Terraform full infra, WIF deployment.

**Definition of Done (Phase 3):**
- [ ] All dbt unit tests (`dbt test --select "test_type:unit"`) and data/contract tests (`dbt build`) pass with `0` errors against a dev/CI BigQuery dataset populated from the two-tenant demo seed (including duplicate events, replayed jobs, scanned/PDF duplicate credentials, `RESUME` uploads, and cohorts below `fairness_min_group_size = 5`).
- [ ] Singular tests prove: (a) duplicate raw `event_id` rows produce zero duplicate staging/mart rows; (b) `RESUME` (`SELF_DECLARED`) and `NEEDS_REVIEW` jobs never inflate shortlists, heatmap coverage, or NAAC counts; (c) suppressed fairness groups have `NULL` rates/numerators/denominators both in BigQuery and API responses; (d) `mart_verified_shortlists` contains zero protected attributes.
- [ ] SQL template static test verifies every query in `BigQueryAnalyticsQueryService` binds `@tenant_id` and sets `maximum_bytes_billed`.
- [ ] Cross-tenant API test confirms Officer of Tenant A never receives Tenant B students, heatmap cells, fairness rows, or NAAC summaries; NAAC CSV export sets `Content-Disposition` and writes `NAAC_NIRF_EXPORTED` to `app.audit_logs`.

---

### 7.4 Phase 4 — Thin Role-Based Frontend (Streamlit) & Optional BI Layer

**Scope In:**
- `proofpath/ui/` Streamlit app (`PROOFPATH_SERVICE=ui` in `Dockerfile` and `docker-compose.yml`) implementing all three role-gated screens (§1.8):
  1. **Student Portal:** drag-and-drop upload with optional `document_type_hint`, auto-polling job status table (`st.fragment(run_every=3)` stopping once all jobs are terminal), verified credential cards, and self-preview link.
  2. **Placement Officer Console:** multi-skill shortlist filter (`all`/`any`, department, graduation year, `min_evidence`) with one-click signed-URL proof preview modal/link (`Machine-verified` badge per §3.6), Altair/Plotly skill-gap heatmap, fairness audit table highlighting `REVIEW` (`DIR < 0.8`) and `INSUFFICIENT_DATA` cohorts, and NAAC/NIRF academic-year summary + CSV download button.
  3. **Admin Ops Console:** `DEAD_LETTER` queue inspector (sorted with `error_retryable=true` first), single & bulk replay controls with mandatory audit reason, user creation/deactivation drawer, tenant policy editor, and filterable `audit_logs` viewer.
- BigQuery Row Access Policy post-hook macro (`apply_row_access_policies.sql`, §5.8) + `docs/LOOKER_STUDIO.md` connection template.

**Scope Out (deferred):** Production GCP Terraform apply, monitoring alerts, load testing.

**Definition of Done (Phase 4):**
- [ ] Import-linter test verifies `proofpath.ui` imports **zero** modules from `proofpath.db`, `proofpath.worker`, `google.cloud`, or `sqlalchemy` (HTTP client `httpx` + `proofpath.contracts` only).
- [ ] End-to-end UI smoke tests (Streamlit `AppTest` + live local API) pass for all 3 roles: student upload → live transition → credential view; officer shortlist → signed preview URL → NAAC CSV download; admin DLQ replay + policy update + audit trail inspection.
- [ ] JWT is stored exclusively in `st.session_state`, cleared on logout or `401`, and never echoed into query parameters or browser local storage.

---

### 7.5 Phase 5 — GCP Infrastructure (Terraform), CI/CD, Observability & Production Hardening

**Scope In:**
- Complete Terraform root & modules (`infra/terraform/`, §6.1–§6.6, §6.8), `scripts/init_secrets.sh`, `Makefile` targets (`gcp-pause`, `gcp-resume`, `deploy-smoke`), and GitHub Actions workflows (`ci.yml`, `deploy.yml` with keyless WIF, §6.7).
- Structured JSON logging with trace correlation & PII scrubbing (§6.8), Cloud Monitoring alerts (`ALT-01`…`ALT-08`), and burst load/spike harness (`scripts/load_test.py` using async `httpx`).
- Two-tenant live GCP demo seed (`demo-college-a`, `demo-college-b`) and operational runbook (`docs/RUNBOOK.md`).

**Definition of Done (Phase 5):**
- [ ] `terraform fmt -check`, `terraform validate`, and `terraform plan` succeed cleanly; `terraform apply` provisions the full stack in `asia-south1` with zero manual console fixes.
- [ ] IAM verification script confirms: (a) no resource uses the default Compute Engine SA; (b) `proofpath-worker` rejects unauthenticated HTTP requests with `403` at the Cloud Run ingress IAM layer; (c) Pub/Sub service-agent holds `roles/pubsub.publisher` on `proof-submissions-dlq` and `roles/pubsub.subscriber` on `proof-submissions-worker-push` (verified by forcing a 10-attempt native dead-letter in `dev`).
- [ ] Push to `main` runs GitHub Actions via WIF, runs `proofpath-migrate`, deploys `worker -> api -> ui`, executes `proofpath-dbt`, and passes `scripts/smoke_test.py`.
- [ ] **Burst load test passes on GCP:** 100 concurrent `POST /v1/submissions` requests (mixed PDFs/images, duplicates, and 5 intentional poison PDFs) achieve **0% 5xx errors**, **p95 upload latency < 800 ms**, bounded worker scaling (`<= 3` instances), **95 jobs in `COMPLETED`/`DUPLICATE_SKIPPED`**, **5 poison jobs in `DEAD_LETTER`**, and matching counts in BigQuery marts after `proofpath-dbt` runs.
- [ ] `make gcp-pause` suspends Cloud SQL (`activation_policy=NEVER`) and `make gcp-resume` restores service cleanly within 5 minutes.


---

## Appendix A — Canonical Repository & Module Layout

Downstream coding agents MUST follow this exact directory layout so imports, Docker builds, CI workflows, and import-linter boundaries align without ad-hoc restructuring:

```
ProofPath/
├── ARCHITECTURE.md
├── pyproject.toml                       # uv project, ruff, mypy, pytest, import-linter configs
├── uv.lock
├── Dockerfile                           # Multi-target or PROOFPATH_SERVICE={api,worker,ui} entrypoint
├── Dockerfile.dbt                       # Lightweight python:3.12-slim + dbt-bigquery image
├── docker-compose.yml                   # Local full stack (postgres, pubsub, pubsub-init, api, worker, local-pusher, ui)
├── Makefile                             # dev, test, lint, export-contracts, gcp-pause, gcp-resume
├── alembic.ini
├── migrations/
│   ├── env.py
│   └── versions/
│       └── 0001_initial.py              # Executes section 2.3/2.5/2.6/2.7/2.8 SQL verbatim
├── contracts/
│   ├── openapi.json                     # Committed FastAPI OpenAPI snapshot
│   └── jsonschema/                      # Exported JSON Schemas (SubmissionEvent, DeadLetterEvent, ExtractedCredential)
├── src/
│   └── proofpath/
│       ├── __init__.py
│       ├── config.py                    # pydantic-settings Settings models per service (Appendix B)
│       ├── cli.py                       # db-bootstrap, create-tenant, seed-demo, pubsub-init, export-schemas, bq-load-local
│       ├── contracts/                   # Pure Pydantic v2 models; zero DB/cloud SDK imports (Section 3)
│       │   ├── common.py
│       │   ├── events.py
│       │   ├── extraction.py
│       │   ├── policy.py
│       │   └── api.py
│       ├── ports/                       # Python typing.Protocol interfaces (Section 1.10)
│       │   ├── storage.py
│       │   ├── messaging.py
│       │   ├── extractor.py
│       │   └── analytics.py
│       ├── adapters/                    # Concrete port implementations (GCP + local/test)
│       │   ├── gcs_storage.py
│       │   ├── local_storage.py
│       │   ├── pubsub_publisher.py
│       │   ├── memory_publisher.py
│       │   ├── gemini_extractor.py
│       │   ├── fake_extractor.py
│       │   ├── bq_analytics.py
│       │   └── jsonl_analytics.py
│       ├── db/
│       │   ├── engine.py                # SQLAlchemy 2.0 engine + startup role safety check (Section 2.2)
│       │   ├── context.py               # tenant_session() and system_session() ONLY (Section 2.4)
│       │   └── models.py                # Typed Mapped[...] ORM definitions mirroring schema `app`
│       ├── services/                    # Domain & application services shared properly
│       │   ├── auth.py                  # Argon2 + PyJWT +kid rotation + login/password functions
│       │   ├── submissions.py           # Chunked stream, magic-byte sniff, sha256, ingestion orchestration
│       │   ├── publishing.py            # SubmissionEvent builder + mark_published helper
│       │   ├── replay.py                # Single & bulk replay orchestration
│       │   └── audit.py                 # Append-only audit helper (never uses RETURNING)
│       ├── observability/
│       │   └── logging.py               # Structured JSON logger + PII/secret scrubber (Section 6.8)
│       ├── api/
│       │   ├── main.py                  # Public FastAPI app (/v1/*, /healthz, /readyz)
│       │   ├── deps.py                  # JWT verification, DB revalidation, require_roles()
│       │   ├── errors.py                # Unified error envelope handlers (Section 4.1)
│       │   └── routers/
│       │       ├── auth.py
│       │       ├── submissions.py
│       │       ├── jobs.py
│       │       ├── credentials.py
│       │       ├── analytics.py
│       │       ├── admin.py
│       │       └── dev_blobs.py         # Mounted ONLY when ENVIRONMENT == "local"
│       ├── worker/
│       │   ├── main.py                  # Internal FastAPI app (/internal/* ONLY)
│       │   ├── consumer.py              # W-0..W-P state machine & lease handling
│       │   ├── dlq_reconciler.py        # /internal/worker/dlq handler
│       │   ├── sweeper.py               # /internal/maintenance/sweep & /internal/exports/student-profiles
│       │   ├── preflight.py             # pypdf[crypto] inspection & text extraction
│       │   ├── normalize.py             # V1..V18 normalization & holder-name matching
│       │   ├── errors.py                # ErrorCode taxonomy & retryability classifier
│       │   └── prompts/
│       │       └── extract_credential_v1.md
│       ├── ui/                          # Streamlit client; HTTP + contracts ONLY
│       │   ├── app.py
│       │   ├── client.py                # httpx wrapper around /v1/*
│       │   └── views/
│       │       ├── student.py
│       │       ├── officer.py
│       │       └── admin.py
│       └── devtools/
│           └── local_pusher.py          # Emulator pull -> push bridge with backoff & 10-attempt DLQ simulation
├── analytics/                           # dbt Core project (Section 5.4)
├── infra/
│   └── terraform/                       # GCP Terraform root & modules (Section 6.1)
├── scripts/
│   ├── init_secrets.sh
│   ├── smoke_test.py
│   └── load_test.py
└── tests/
    ├── fixtures/                        # Synthetic valid, scanned, duplicate, encrypted, and corrupt PDFs/PNGs
    ├── unit/
    ├── rls/                             # Adversarial cross-tenant & DB trigger tests
    ├── integration/
    └── e2e/
```

---

## Appendix B — Environment Variables & Configuration Matrix

Configuration is validated at process startup using `pydantic-settings`. Unknown required variables fail startup immediately.

| Variable | Type | Default (`local` / `gcp`) | Consumed By | Purpose / Notes |
|---|---|---|---|---|
| `PROOFPATH_SERVICE` | `api\|worker\|ui` | required | Entrypoint | Selects runtime process in `proofpath-app` container |
| `ENVIRONMENT` | `local\|ci\|dev\|prod` | `local` | All | Controls dev-only routes (`/v1/dev/blobs`) and log formatting |
| `GCP_PROJECT_ID` | `str` | `proofpath-local` / required | API, Worker, dbt | GCP project identifier |
| `GCP_REGION` | `str` | `asia-south1` | Worker | Vertex AI Gemini endpoint region |
| `DATABASE_URL` | `str` | required | API, Worker, Migrate | `postgresql+psycopg://<role>:<pw>@.../proofpath` (Unix socket on Cloud Run) |
| `DB_POOL_SIZE` | `int` | `3` (API), `2` (Worker) | API, Worker | Must satisfy connection budget (§2.9) |
| `STORAGE_BACKEND` | `local\|gcs` | `local` / `gcs` | API, Worker | Selects `BlobStorage` adapter |
| `RAW_BUCKET_NAME` | `str` | `local-raw` / `${project}-proofpath-raw` | API, Worker | Target GCS bucket |
| `LOCAL_BLOB_DIR` | `str` | `./var/blobs` | API, Worker | Shared volume path when `STORAGE_BACKEND=local` |
| `LOCAL_BLOB_SIGNING_SECRET` | `str` | dev-only default | API | HMAC secret for `/v1/dev/blobs/{key}` |
| `SIGNING_SERVICE_ACCOUNT_EMAIL` | `str \| None` | `None` / `sa-api@...` | API | Used for keyless IAM `signBlob` V4 signed URLs |
| `MESSAGING_BACKEND` | `pubsub\|memory` | `pubsub` | API, Worker | Selects `EventPublisher` adapter |
| `PUBSUB_EMULATOR_HOST` | `str \| None` | `pubsub:8085` / `None` | API, Worker, Pusher | Redirects `google-cloud-pubsub` client to local emulator |
| `PUBSUB_SUBMISSIONS_TOPIC` | `str` | `projects/.../topics/proof-submissions` | API, Worker | Main event topic |
| `PUBSUB_DLQ_TOPIC` | `str` | `projects/.../topics/proof-submissions-dlq` | Worker | Dead-letter topic |
| `EXPECTED_PUSH_SUBSCRIPTION` | `str` | `projects/.../subscriptions/proof-submissions-worker-push` | Worker | Verified in `W-0` |
| `EXPECTED_DLQ_SUBSCRIPTION` | `str` | `projects/.../subscriptions/proof-submissions-dlq-reconciler` | Worker | Verified in `/internal/worker/dlq` |
| `JWT_SIGNING_KEYS_JSON` | `SecretStr` | Secret Manager | API | JSON keyset `{"current_kid":..., "keys":{...}}` (§4.2) |
| `JWT_ISSUER` | `str` | `proofpath` | API | `iss` claim |
| `JWT_AUDIENCE` | `str` | `proofpath-api` | API | `aud` claim |
| `JWT_ACCESS_TTL_SECONDS` | `int` | `3600` | API | Access token lifetime (1 hour) |
| `EXTRACTOR_BACKEND` | `fake\|gemini` | `fake` / `gemini` | Worker | Selects `CredentialExtractor` adapter |
| `GEMINI_BACKEND` | `vertex\|developer_api` | `vertex` | Worker | `vertex` uses ADC on GCP; `developer_api` uses `GEMINI_API_KEY` |
| `GEMINI_MODEL` | `str` | `gemini-2.5-flash` | Worker | Model name stored on `jobs.llm_model` |
| `GEMINI_TIMEOUT_SECONDS` | `int` | `60` | Worker | Per-call HTTP timeout |
| `GEMINI_MAX_CONCURRENCY` | `int` | `4` | Worker | Per-instance `asyncio.Semaphore` cap |
| `WORKER_MAX_ATTEMPTS` | `int` | `5` | Worker | Max extraction attempts before `DEAD_LETTER` |
| `WORKER_LEASE_SECONDS` | `int` | `360` | Worker | DB lease duration on `PROCESSING` jobs |
| `WORKER_PROCESSING_BUDGET_SECONDS` | `int` | `240` | Worker | Total wall-clock budget for step `W-5d` |
| `ANALYTICS_BACKEND` | `jsonl\|bigquery\|null` | `jsonl` / `bigquery` | API, Worker | Selects `AnalyticsSink` & `AnalyticsQueryService` |
| `BQ_RAW_DATASET` | `str` | `raw` | Worker | Target dataset for `verification_events` & snapshots |
| `BQ_MARTS_DATASET` | `str` | `marts` | API | Source dataset for `/v1/analytics/*` |
| `BQ_MAX_BYTES_BILLED` | `int` | `1073741824` (1 GiB) | API | Per-query cost guard on BigQuery |
| `UI_API_BASE_URL` | `str` | `http://api:8000` / Cloud Run API URL | UI | Base URL for Streamlit `httpx` client |

---

## Appendix C — Failure Edge-Case & Recovery Catalogue

| # | Failure / Edge Scenario | Exact System Behavior | Data & Recovery Guarantee |
|---|---|---|---|
| F-01 | Client disconnects mid-upload | Stream aborts in `ING-7`; no GCS object or DB row is written. | Clean no-op; client retries safely. |
| F-02 | Client retries upload after network drop (`Idempotency-Key` set) | `ING-8` finds `(tenant_id, submitted_by, key)` with matching `sha256` and replays original `202` + `Idempotent-Replayed: true`. | Zero duplicate jobs created. |
| F-03 | GCS write succeeds (`ING-9`), PostgreSQL `Txn C` fails (`ING-10`) | API deletes the GCS object best-effort and returns `503 DATABASE_UNAVAILABLE`. | No zombie `QUEUED` job; any rare un-deleted blob is inert and aged out by GCS lifecycle. |
| F-04 | PostgreSQL `Txn C` commits (`ING-10`), Pub/Sub publish times out (`ING-11`) | `published_at` remains `NULL`; API still returns `202 Accepted`. Sweeper (`UNPUBLISHED`, every 5 min) publishes event and sets `published_at`. | Zero lost jobs; eventual processing within ≤ 7 min. |
| F-05 | Same certificate uploaded twice sequentially | Second job sees existing `COMPLETED` row on `(tenant_id, sha256)` in `W-5b`, transitions to `DUPLICATE_SKIPPED` with `canonical_job_id`, acks `200`. | Zero LLM spend; verified skill/NAAC counts never double-count. |
| F-06 | Same certificate uploaded twice **simultaneously** (race) | Both workers run extraction; second `Txn T2` hits `UniqueViolation` on `uq_jobs_completed_sha`, rolls back, queries winner, and marks itself `DUPLICATE_SKIPPED`. | Database index guarantees at most one `COMPLETED` row per `(tenant_id, sha256)`. |
| F-07 | Password-protected, corrupt, or non-credential PDF | Preflight / V2 raises non-retryable error (`PDF_ENCRYPTED`, `PDF_CORRUPT`, `NOT_A_SUPPORTED_DOCUMENT`); worker publishes `DeadLetterEvent`, sets `DEAD_LETTER`, acks `200`. | Poison files never block healthy queue traffic. |
| F-08 | Gemini returns `429 RESOURCE_EXHAUSTED` or `503` burst | Worker reverts job to `QUEUED` (`W-F1`), increments `attempt_count`, returns `503`; Pub/Sub backs off exponentially (`10s -> 600s`) up to 5 attempts. | Smooth traffic absorption; if outage outlasts 5 attempts, job lands in `DEAD_LETTER` (`error_retryable=true`) for 1-click bulk replay. |
| F-09 | Worker container OOMs or crashes mid-extraction | Lease expires after `360s`; Pub/Sub redelivery (or sweeper `LEASE_EXPIRED`) reclaims the job with a new `lease_token`. If a zombie worker wakes up late, `Txn T2` updates `0` rows (`lease_token` mismatch) and exits harmlessly. | No stuck `PROCESSING` jobs and no split-brain overwrites. |
| F-10 | PostgreSQL `Txn T2` (`COMPLETED`) commits, BigQuery `insertAll` fails (`W-6`) | `analytics_exported_at` stays `NULL`; worker returns `503`. Next Pub/Sub delivery hits `W-3` (already terminal) and retries **only** `W-6` (sweeper `ANALYTICS_UNEXPORTED` backs it up). | Commit-first, ack-second: operational result is durable immediately; analytics catches up with zero re-extraction; `event_id` dedup prevents duplicate warehouse rows. |
| F-11 | Worker completely unreachable / crashing before DB claim for 10 deliveries | Pub/Sub native dead-letter policy forwards raw `SubmissionEvent` to `proof-submissions-dlq`; `/internal/worker/dlq` reconciler marks job `DEAD_LETTER` (`DELIVERY_ATTEMPTS_EXHAUSTED`). | Database state always reflects Pub/Sub DLQ reality. |
| F-12 | Two admins click Replay on the same `DEAD_LETTER` job concurrently | `RPL-2` acquires `SELECT ... FOR UPDATE`; first request transitions `DEAD_LETTER -> QUEUED` (`202`); second sees `QUEUED` and returns `409 JOB_NOT_REPLAYABLE`. | Exactly one replay triggered. |

---

## Appendix D — Architecture Boundary & Test Enforcement Rules

`pyproject.toml` MUST configure `import-linter` (`lint-imports` in CI) with these four contracts:

1. **Contracts purity:** `proofpath.contracts` is a leaf package — forbidden from importing `proofpath.db`, `proofpath.adapters`, `proofpath.api`, `proofpath.worker`, `proofpath.ui`, `sqlalchemy`, `fastapi`, or `google.cloud.*`.
2. **API / Worker isolation:** `proofpath.api` MUST NOT import `proofpath.worker`, and `proofpath.worker` MUST NOT import `proofpath.api`.
3. **System session restriction:** `proofpath.api.routers` MUST NOT import `system_session` from `proofpath.db.context` (§2.4).
4. **Thin UI purity:** `proofpath.ui` MUST NOT import `proofpath.db`, `proofpath.adapters`, `proofpath.services`, `proofpath.worker`, `sqlalchemy`, or `google.cloud.*`.

---

## Appendix E — Architecture Decision Log

| ADR | Decision | Alternatives Rejected | Rationale |
|---|---|---|---|
| **ADR-01** | **PostgreSQL RLS with `RESTRICTIVE` tenant guard + parameterized `set_config(..., true)` + narrow `SECURITY DEFINER` helpers** | App-only `WHERE tenant_id = ...`; separate DB per tenant; runtime role with `BYPASSRLS` | Gives hard database-level isolation in a single low-cost Cloud SQL instance, prevents SQL injection on GUC setting, and avoids giving any runtime connection `BYPASSRLS`. |
| **ADR-02** | **Commit job first + `published_at` sweeper ("outbox on `jobs`") instead of publish-before-commit or a separate outbox relay daemon** | Publish before DB commit; Debezium/CDC outbox | Publishing before commit causes `JOB_NOT_FOUND` races on fast workers; CDC adds always-on infra cost. `published_at` + the 5-minute sweeper achieves zero-loss delivery with zero extra tables or daemons. |
| **ADR-03** | **`app.jobs.status = 'DEAD_LETTER'` as the authoritative DLQ, backed by Pub/Sub `proof-submissions-dlq` + reconciler** | Inspecting/replaying directly from Pub/Sub pull subscriptions | Pub/Sub messages cannot be filtered by tenant, audited under RLS, or joined with user context cleanly. Reconciling every dead-letter path into `app.jobs` powers RBAC-safe UI inspection and transactional replay (`409` guards). |
| **ADR-04** | **Two-layer deduplication: SHA-256 byte dedup in OLTP (`uq_jobs_completed_sha`) + semantic entity resolution in dbt (`int_credentials_resolved`)** | Hash-only dedup; LLM-based fuzzy dedup on write path | Exact byte dedup stops retries and re-uploads in O(1) before paying for Gemini; dbt entity resolution catches a student uploading both a PDF and a phone photo of the same certificate without slowing ingestion. |
| **ADR-05** | **BigQuery `insertAll` with deterministic `uuid5` `insertId` + dbt incremental `merge` on `event_id`** | Cloud SQL federated queries (`EXTERNAL_QUERY`); Datastream CDC | Federated queries couple analytics load to the tiny OLTP instance; Datastream adds continuous cost. Deterministic `event_id` streaming + free 6h snapshot load jobs keep OLTP/OLAP decoupled at near-$0 BigQuery cost. |
| **ADR-06** | **Single `proofpath-app` container image for `api`, `worker`, and `ui` (plus separate `proofpath-dbt` image)** | Three separate Python Dockerfiles and dependency trees | Eliminates contract drift across services, cuts CI build time by ~65%, and guarantees atomic digest promotion while keeping `/internal/*` routes unmounted in `api`. |
| **ADR-07** | **Phase 4 Amendment: Thin React 19 + TypeScript (strict) + Vite 8 + Tailwind CSS v4 SPA (`frontend/`, `Dockerfile.ui` with `nginx:alpine` `/v1/*` proxy) instead of Streamlit** | Streamlit UI in `proofpath/ui/` | Provides instant client-side transitions, strict TypeScript contract alignment with `contracts/openapi.json`, memory-only JWT state (zero `localStorage`/`sessionStorage`/URL storage), and CORS-free `/v1/*` proxying via Vite/nginx while preserving `proofpath.ui` import-linter isolation. |
