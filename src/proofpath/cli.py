"""ProofPath administrative & developer CLI (ARCHITECTURE.md §2.2, §2.10, §3.8, §4.1)."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
from pathlib import Path

from psycopg import sql
from sqlalchemy import create_engine, text

from proofpath.config import get_settings, normalize_postgres_url
from proofpath.contracts.events import DeadLetterEvent, SubmissionEvent
from proofpath.contracts.extraction import ExtractedCredential
from proofpath.contracts.policy import TenantPolicy
from proofpath.services.auth import hash_password


def _owner_database_url() -> str:
    url = os.environ.get("OWNER_DATABASE_URL") or get_settings().owner_database_url
    if not url:
        url = os.environ.get("DATABASE_URL") or get_settings().database_url
    return normalize_postgres_url(url)


def cmd_db_bootstrap(_args: argparse.Namespace) -> int:
    """Create non-superuser runtime roles proofpath_app & proofpath_worker idempotently (§2.2)."""
    owner_url = _owner_database_url()
    app_pw = os.environ.get("DB_APP_PASSWORD") or get_settings().db_app_password
    worker_pw = os.environ.get("DB_WORKER_PASSWORD") or get_settings().db_worker_password

    engine = create_engine(owner_url)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    """
                    DO $$
                    BEGIN
                      IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'proofpath_app') THEN
                        CREATE ROLE proofpath_app
                          LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOREPLICATION;
                      ELSE
                        ALTER ROLE proofpath_app
                          LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOREPLICATION;
                      END IF;
                      IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'proofpath_worker') THEN
                        CREATE ROLE proofpath_worker
                          LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOREPLICATION;
                      ELSE
                        ALTER ROLE proofpath_worker
                          LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOREPLICATION;
                      END IF;
                    END $$;
                    """
                )
            )
            db_name = conn.execute(text("SELECT current_database()")).scalar_one()
            raw_conn = conn.connection.dbapi_connection
            if raw_conn is not None:
                cur = raw_conn.cursor()
                try:
                    if app_pw:
                        cur.execute(
                            sql.SQL("ALTER ROLE proofpath_app PASSWORD {}").format(
                                sql.Literal(app_pw)
                            )
                        )
                    if worker_pw:
                        cur.execute(
                            sql.SQL("ALTER ROLE proofpath_worker PASSWORD {}").format(
                                sql.Literal(worker_pw)
                            )
                        )
                    cur.execute(
                        sql.SQL(
                            "GRANT CONNECT ON DATABASE {} TO proofpath_app, proofpath_worker"
                        ).format(sql.Identifier(db_name))
                    )
                finally:
                    cur.close()
            conn.execute(
                text(
                    """
                    GRANT USAGE ON SCHEMA public TO proofpath_app, proofpath_worker;
                    ALTER ROLE proofpath_app    SET search_path = app, pg_catalog;
                    ALTER ROLE proofpath_worker SET search_path = app, pg_catalog;
                    ALTER ROLE proofpath_app    SET statement_timeout = '15s';
                    ALTER ROLE proofpath_worker SET statement_timeout = '30s';
                    ALTER ROLE proofpath_app    SET idle_in_transaction_session_timeout = '30s';
                    ALTER ROLE proofpath_worker SET idle_in_transaction_session_timeout = '30s';
                    DO $$
                    BEGIN
                      REVOKE CREATE ON SCHEMA public FROM PUBLIC;
                    EXCEPTION WHEN insufficient_privilege THEN
                      NULL;
                    END $$;
                    """
                )
            )
    finally:
        engine.dispose()
    print("db-bootstrap completed: proofpath_app and proofpath_worker configured.")
    return 0


def cmd_create_tenant(args: argparse.Namespace) -> int:
    """Provision a new tenant and its initial admin user as proofpath_owner (§2.10)."""
    owner_url = _owner_database_url()
    password = args.admin_password or secrets.token_urlsafe(15)
    pw_hash = hash_password(password)

    engine = create_engine(owner_url)
    try:
        with engine.begin() as conn:
            tenant_id = conn.execute(
                text(
                    """
                    INSERT INTO app.tenants (slug, name, aishe_code)
                    VALUES (:slug, :name, :aishe_code)
                    RETURNING tenant_id
                    """
                ),
                {
                    "slug": args.slug.strip().lower(),
                    "name": args.name.strip(),
                    "aishe_code": args.aishe_code,
                },
            ).scalar_one()

            user_id = conn.execute(
                text(
                    """
                    INSERT INTO app.users (tenant_id, email, password_hash, role, full_name)
                    VALUES (:tenant_id, :email, :password_hash, 'admin', :full_name)
                    RETURNING user_id
                    """
                ),
                {
                    "tenant_id": tenant_id,
                    "email": args.admin_email.strip().lower(),
                    "password_hash": pw_hash,
                    "full_name": args.admin_name.strip(),
                },
            ).scalar_one()

            conn.execute(
                text(
                    """
                    INSERT INTO app.audit_logs (
                        tenant_id, actor_user_id, actor_role, action,
                        resource_type, resource_id, details
                    ) VALUES (
                        :tenant_id, NULL, 'system', 'USER_CREATED',
                        'user', :resource_id, '{"bootstrap": true}'::jsonb
                    )
                    """
                ),
                {"tenant_id": tenant_id, "resource_id": str(user_id)},
            )
    finally:
        engine.dispose()

    print(
        json.dumps(
            {
                "tenant_id": str(tenant_id),
                "slug": args.slug.strip().lower(),
                "admin_user_id": str(user_id),
                "admin_email": args.admin_email.strip().lower(),
                "initial_password": password,
            },
            indent=2,
        )
    )
    return 0


def cmd_seed_demo(_args: argparse.Namespace) -> int:
    """Idempotently seed demo-college-a and demo-college-b for multi-tenant isolation demos."""
    owner_url = _owner_database_url()
    demo_pw_hash = hash_password("DemoPassw0rd!2026")

    tenants = [
        (
            "demo-college-a",
            "Demo Institute of Technology A",
            "C-10001",
            [
                ("admin@demo-a.edu.in", "admin", "Dr. Meera Nair", None),
                ("officer@demo-a.edu.in", "placement_officer", "Rohan Kulkarni", None),
                (
                    "asha@demo-a.edu.in",
                    "student",
                    "Asha Rao",
                    ("21CSE042", "CSE", "BTECH", 2023, 2027, "CSE-A", "FEMALE", "GEN"),
                ),
                (
                    "vikram@demo-a.edu.in",
                    "student",
                    "Vikram Iyer",
                    ("21ECE019", "ECE", "BTECH", 2023, 2027, "ECE-A", "MALE", "OBC"),
                ),
            ],
        ),
        (
            "demo-college-b",
            "Demo Engineering College B",
            "C-20002",
            [
                ("admin@demo-b.edu.in", "admin", "Prof. Rajesh Sharma", None),
                ("officer@demo-b.edu.in", "placement_officer", "Ananya Deshmukh", None),
                (
                    "kabir@demo-b.edu.in",
                    "student",
                    "Kabir Mehta",
                    ("21CSE101", "CSE", "BTECH", 2023, 2027, "CSE-B", "MALE", "GEN"),
                ),
            ],
        ),
    ]

    engine = create_engine(owner_url)
    try:
        with engine.begin() as conn:
            for slug, name, aishe, users in tenants:
                tenant_id = conn.execute(
                    text(
                        """
                        INSERT INTO app.tenants (slug, name, aishe_code)
                        VALUES (:slug, :name, :aishe)
                        ON CONFLICT (slug) DO UPDATE SET name = EXCLUDED.name
                        RETURNING tenant_id
                        """
                    ),
                    {"slug": slug, "name": name, "aishe": aishe},
                ).scalar_one()

                for email, role, full_name, prof in users:
                    conn.execute(
                        text(
                            """
                            INSERT INTO app.users (
                                tenant_id, email, password_hash, role, full_name,
                                roll_number, department, program, admission_year,
                                graduation_year, cohort_code, gender, social_category
                            ) VALUES (
                                :tenant_id, :email, :pw_hash, :role, :full_name,
                                :roll, :dept, :prog, :adm, :grad, :cohort, :gender, :cat
                            )
                            ON CONFLICT (tenant_id, email) DO NOTHING
                            """
                        ),
                        {
                            "tenant_id": tenant_id,
                            "email": email,
                            "pw_hash": demo_pw_hash,
                            "role": role,
                            "full_name": full_name,
                            "roll": prof[0] if prof else None,
                            "dept": prof[1] if prof else None,
                            "prog": prof[2] if prof else None,
                            "adm": prof[3] if prof else None,
                            "grad": prof[4] if prof else None,
                            "cohort": prof[5] if prof else None,
                            "gender": prof[6] if prof else None,
                            "cat": prof[7] if prof else None,
                        },
                    )
    finally:
        engine.dispose()

    print("seed-demo completed (password for all demo users: DemoPassw0rd!2026).")
    return 0


def cmd_seed_showcase(_args: argparse.Namespace) -> int:
    """Idempotently seed rich showcase data for local UI demos without breaking seed-demo."""
    from proofpath.showcase_seed import seed_showcase

    settings = get_settings()
    summary = seed_showcase(
        _owner_database_url(),
        local_blob_dir=settings.local_blob_dir,
        local_analytics_dir=settings.local_analytics_dir,
    )
    ins = summary["inserted"]
    tot = summary["totals"]
    print("seed-showcase completed (password for all demo users: DemoPassw0rd!2026)")
    print(f"{'Entity':<16} {'Inserted':>10} {'Total':>10}")
    print("-" * 38)
    for k in ("users", "jobs", "assessments", "share_links"):
        print(f"{k:<16} {ins[k]:>10} {tot[k]:>10}")
    print(f"{'jsonl_events':<16} {ins['jsonl_events']:>10} {'—':>10}")
    print(f"{'audit_logs':<16} {'(append)':>10} {tot['audit_logs']:>10}")
    print(f"Asha verify URL : {summary['asha_verify_url']}")
    print(f"Rohan verify URL: {summary['rohan_verify_url']}")
    return 0


def cmd_pubsub_init(_args: argparse.Namespace) -> int:
    """Create Pub/Sub topics and subscriptions in local emulator (idempotent, §1.10)."""
    import google.cloud.pubsub_v1 as pubsub_v1
    from google.api_core.exceptions import AlreadyExists

    settings = get_settings()
    publisher = pubsub_v1.PublisherClient()
    subscriber = pubsub_v1.SubscriberClient()

    topics = [settings.pubsub_submissions_topic, settings.pubsub_dlq_topic]
    for topic in topics:
        try:
            publisher.create_topic(request={"name": topic})
            print(f"Created topic {topic}")
        except AlreadyExists:
            print(f"Topic already exists: {topic}")

    subscriptions = [
        (settings.expected_push_subscription, settings.pubsub_submissions_topic),
        (settings.expected_dlq_subscription, settings.pubsub_dlq_topic),
        (
            f"projects/{settings.gcp_project_id}/subscriptions/proof-submissions-dlq-archive",
            settings.pubsub_dlq_topic,
        ),
    ]
    for sub_name, topic in subscriptions:
        try:
            subscriber.create_subscription(request={"name": sub_name, "topic": topic})
            print(f"Created subscription {sub_name} -> {topic}")
        except AlreadyExists:
            print(f"Subscription already exists: {sub_name}")
    return 0


def _render_json(obj: object) -> str:
    return json.dumps(obj, indent=2, sort_keys=True) + "\n"


def cmd_export_schemas(args: argparse.Namespace) -> int:
    """Export Pydantic JSON Schemas and OpenAPI snapshot; supports --check for CI (§3.8, §4.1)."""
    from proofpath.adapters.memory_publisher import InMemoryPublisher
    from proofpath.api.main import create_app
    from proofpath.config import Settings

    root = Path(args.output_dir).resolve()
    jsonschema_dir = root / "jsonschema"
    jsonschema_dir.mkdir(parents=True, exist_ok=True)

    schemas = {
        "SubmissionEvent.v1.0.json": SubmissionEvent.model_json_schema(),
        "DeadLetterEvent.v1.0.json": DeadLetterEvent.model_json_schema(),
        "ExtractedCredential.v1.0.json": ExtractedCredential.model_json_schema(),
        "TenantPolicy.v1.0.json": TenantPolicy.model_json_schema(),
    }

    # Build app in non-local environment so OpenAPI snapshot excludes local dev_blobs route
    app = create_app(
        Settings(environment="prod", messaging_backend="memory"),
        publisher=InMemoryPublisher(),
        verify_db_role_on_startup=False,
    )
    openapi_doc = app.openapi()

    targets: dict[Path, str] = {
        jsonschema_dir / name: _render_json(doc) for name, doc in schemas.items()
    }
    targets[root / "openapi.json"] = _render_json(openapi_doc)

    if args.check:
        mismatches: list[str] = []
        for path, expected in targets.items():
            if not path.exists() or path.read_text(encoding="utf-8") != expected:
                mismatches.append(str(path))
        if mismatches:
            print("Contract snapshots out of date:", ", ".join(mismatches), file=sys.stderr)
            return 1
        print("All contract and OpenAPI snapshots match.")
        return 0

    for path, content in targets.items():
        path.write_text(content, encoding="utf-8")
        print(f"Wrote {path}")
    return 0


def cmd_bq_load_local(args: argparse.Namespace) -> int:
    """Load ./var/analytics/*.jsonl into a personal dev BigQuery dataset (§1.10)."""
    import google.cloud.bigquery as bigquery

    settings = get_settings()
    analytics_dir = Path(args.input_dir or settings.local_analytics_dir).resolve()
    dataset = args.dataset or settings.bq_raw_dataset
    project = args.project_id or settings.gcp_project_id
    client = bigquery.Client(project=project)

    events_file = analytics_dir / "verification_events.jsonl"
    if events_file.is_file():
        rows = [
            json.loads(line)
            for line in events_file.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        if rows:
            table_id = f"{project}.{dataset}.verification_events"
            job = client.load_table_from_json(
                rows,
                table_id,
                job_config=bigquery.LoadJobConfig(
                    write_disposition=bigquery.WriteDisposition.WRITE_APPEND
                ),
            )
            job.result(timeout=60)
            print(f"Loaded {len(rows)} verification events into {table_id}")

    for snap_file in sorted(analytics_dir.glob("student_profile_snapshots_*.jsonl")):
        rows = [
            json.loads(line)
            for line in snap_file.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        if rows:
            part = snap_file.stem.replace("student_profile_snapshots_", "").replace("-", "")
            table_id = f"{project}.{dataset}.student_profile_snapshots${part}"
            job = client.load_table_from_json(
                rows,
                table_id,
                job_config=bigquery.LoadJobConfig(
                    write_disposition=bigquery.WriteDisposition.WRITE_TRUNCATE
                ),
            )
            job.result(timeout=60)
            print(f"Loaded {len(rows)} profile snapshots into {table_id}")

    tenants_file = analytics_dir / "tenant_snapshots.jsonl"
    if tenants_file.is_file():
        rows = [
            json.loads(line)
            for line in tenants_file.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        if rows:
            table_id = f"{project}.{dataset}.tenant_snapshots"
            job = client.load_table_from_json(
                rows,
                table_id,
                job_config=bigquery.LoadJobConfig(
                    write_disposition=bigquery.WriteDisposition.WRITE_TRUNCATE
                ),
            )
            job.result(timeout=60)
            print(f"Loaded {len(rows)} tenant snapshots into {table_id}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="proofpath", description="ProofPath CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_boot = sub.add_parser("db-bootstrap", help="Create runtime PostgreSQL roles")
    p_boot.set_defaults(func=cmd_db_bootstrap)

    p_tenant = sub.add_parser("create-tenant", help="Provision a new tenant and admin user")
    p_tenant.add_argument("--slug", required=True)
    p_tenant.add_argument("--name", required=True)
    p_tenant.add_argument("--aishe-code", default=None)
    p_tenant.add_argument("--admin-email", required=True)
    p_tenant.add_argument("--admin-name", required=True)
    p_tenant.add_argument("--admin-password", default=None)
    p_tenant.set_defaults(func=cmd_create_tenant)

    p_seed = sub.add_parser("seed-demo", help="Seed demo-college-a and demo-college-b")
    p_seed.set_defaults(func=cmd_seed_demo)

    p_show = sub.add_parser(
        "seed-showcase",
        help="Idempotently seed showcase credentials, assessments, and share links",
    )
    p_show.set_defaults(func=cmd_seed_showcase)

    p_ps = sub.add_parser("pubsub-init", help="Create topics and subscriptions in Pub/Sub emulator")
    p_ps.set_defaults(func=cmd_pubsub_init)

    p_exp = sub.add_parser("export-schemas", help="Export JSON Schema and OpenAPI snapshots")
    p_exp.add_argument("--output-dir", default="contracts")
    p_exp.add_argument("--check", action="store_true")
    p_exp.set_defaults(func=cmd_export_schemas)

    p_bq = sub.add_parser("bq-load-local", help="Load local JSONL analytics into dev BigQuery")
    p_bq.add_argument("--input-dir", default=None)
    p_bq.add_argument("--dataset", default=None)
    p_bq.add_argument("--project-id", default=None)
    p_bq.set_defaults(func=cmd_bq_load_local)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
