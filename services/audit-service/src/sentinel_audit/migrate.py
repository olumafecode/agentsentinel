"""Creates and updates the audit schema (US-19.1), and beside it the gateway's record
of decisions by correlation ID (US-23b.1, ADR-028).

Migrations are the numbered SQL files in ``sentinel_audit/migrations``. Each runs
once, in order, and is recorded in ``audit.schema_migrations``. Everything happens in
one transaction under a lock, so two migrators started together cannot clash and a
failed migration leaves the database as it was.

Before the SQL runs, the gateway's login role is created, or its password updated:
the password comes from configuration, so it cannot live in a SQL file. The
read-only role ``audit_reader`` (ADR-022) is created the same way, and can log in
only when a password is given for it.
"""

from importlib.resources import files

import psycopg
from psycopg import sql

GATEWAY_ROLE = "sentinel_gateway"
READER_ROLE = "audit_reader"
MIN_PASSWORD_LENGTH = 16
_MIGRATION_LOCK = 7_021_786_416_712_066_001


def pending_migrations() -> list[tuple[str, str]]:
    """Every migration as (version, SQL), in the order it must run."""
    folder = files("sentinel_audit").joinpath("migrations")
    scripts = sorted(
        (entry.name.removesuffix(".sql"), entry.read_text(encoding="utf-8"))
        for entry in folder.iterdir()
        if entry.name.endswith(".sql")
    )
    return scripts


def migrate(
    admin_url: str, gateway_password: str, reader_password: str | None = None
) -> list[str]:
    """Bring the audit schema up to date and return the versions applied now.

    With ``reader_password`` the read-only role can log in with it; without, it
    exists but cannot log in.
    """
    if len(gateway_password) < MIN_PASSWORD_LENGTH:
        raise ValueError(
            f"the gateway's database password must be at least {MIN_PASSWORD_LENGTH} "
            "characters long"
        )
    if reader_password is not None and len(reader_password) < MIN_PASSWORD_LENGTH:
        raise ValueError(
            "the audit reader's database password must be at least "
            f"{MIN_PASSWORD_LENGTH} characters long"
        )
    applied_now = []
    with psycopg.connect(admin_url) as conn, conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (_MIGRATION_LOCK,))
        conn.execute("CREATE SCHEMA IF NOT EXISTS audit")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS audit.schema_migrations ("
            " version text PRIMARY KEY,"
            " applied_at timestamptz NOT NULL DEFAULT now())"
        )
        _ensure_role(conn, GATEWAY_ROLE, gateway_password)
        _ensure_role(conn, READER_ROLE, reader_password)
        done = {
            row[0]
            for row in conn.execute("SELECT version FROM audit.schema_migrations")
        }
        for version, script in pending_migrations():
            if version in done:
                continue
            conn.execute(script)
            conn.execute(
                "INSERT INTO audit.schema_migrations (version) VALUES (%s)", (version,)
            )
            applied_now.append(version)
    return applied_now


def _ensure_role(conn: psycopg.Connection, role: str, password: str | None) -> None:
    """Create ``role`` or update it. Without a password it cannot log in.

    A new role gets no rights beyond logging in. For a role that exists, only the
    login and the password change, and the role is then checked for rights it must
    not have: a hosted database's own administrator, such as Render's default user,
    is not a superuser, and PostgreSQL lets only a superuser name the SUPERUSER
    attribute in ALTER ROLE (ADR-027).
    """
    exists = conn.execute(
        "SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)
    ).fetchone()
    login = (
        sql.SQL("LOGIN PASSWORD {}").format(sql.Literal(password))
        if password is not None
        else sql.SQL("NOLOGIN")
    )
    if exists:
        conn.execute(
            sql.SQL("ALTER ROLE {} WITH {}").format(sql.Identifier(role), login)
        )
        _check_limited(conn, role)
        return
    conn.execute(
        sql.SQL("CREATE ROLE {} WITH {} NOSUPERUSER NOCREATEDB NOCREATEROLE").format(
            sql.Identifier(role), login
        )
    )


def _check_limited(conn: psycopg.Connection, role: str) -> None:
    """Refuse to go on when ``role`` has a right it must not have."""
    row = conn.execute(
        "SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls"
        " FROM pg_roles WHERE rolname = %s",
        (role,),
    ).fetchone()
    names = ("SUPERUSER", "CREATEDB", "CREATEROLE", "REPLICATION", "BYPASSRLS")
    extra = [name for name, held in zip(names, row, strict=True) if held]
    if extra:
        raise ValueError(
            f"the role {role} has {', '.join(extra)}, which it must not have; "
            "a superuser must remove it"
        )
