"""Creates and updates the explanation service's schema (US-06a.2).

The same pattern as the audit trail's migrator (services/audit-service): numbered
SQL files in ``rag_service/migrations``, each run once and recorded in
``rag.schema_migrations``, all in one transaction under a lock. Before the SQL runs,
the vector extension is created if it is missing, and the service's login role is
created or its password updated, since the password comes from configuration.
"""

from importlib.resources import files

import psycopg
from psycopg import sql

SERVICE_ROLE = "rag_service"
MIN_PASSWORD_LENGTH = 16
_MIGRATION_LOCK = 7_021_786_416_712_066_002


def pending_migrations() -> list[tuple[str, str]]:
    """Every migration as (version, SQL), in the order it must run."""
    folder = files("rag_service").joinpath("migrations")
    return sorted(
        (entry.name.removesuffix(".sql"), entry.read_text(encoding="utf-8"))
        for entry in folder.iterdir()
        if entry.name.endswith(".sql")
    )


def migrate(admin_url: str, service_password: str) -> list[str]:
    """Bring the schema up to date and return the versions applied now."""
    if len(service_password) < MIN_PASSWORD_LENGTH:
        raise ValueError(
            "the explanation service's database password must be at least "
            f"{MIN_PASSWORD_LENGTH} characters long"
        )
    applied_now = []
    with psycopg.connect(admin_url) as conn, conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (_MIGRATION_LOCK,))
        conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
        conn.execute("CREATE SCHEMA IF NOT EXISTS rag")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS rag.schema_migrations ("
            " version text PRIMARY KEY,"
            " applied_at timestamptz NOT NULL DEFAULT now())"
        )
        _ensure_role(conn, service_password)
        done = {
            row[0] for row in conn.execute("SELECT version FROM rag.schema_migrations")
        }
        for version, script in pending_migrations():
            if version in done:
                continue
            conn.execute(script)
            conn.execute(
                "INSERT INTO rag.schema_migrations (version) VALUES (%s)", (version,)
            )
            applied_now.append(version)
    return applied_now


def _ensure_role(conn: psycopg.Connection, password: str) -> None:
    exists = conn.execute(
        "SELECT 1 FROM pg_roles WHERE rolname = %s", (SERVICE_ROLE,)
    ).fetchone()
    verb = "ALTER" if exists else "CREATE"
    conn.execute(
        sql.SQL(
            "{} ROLE {} WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD {}"
        ).format(sql.SQL(verb), sql.Identifier(SERVICE_ROLE), sql.Literal(password))
    )
