"""Commands of the approval service (US-03). From the repository root:

    py -m approval_service migrate   create or update the approvals schema and the service's role
    py -m approval_service seed      create the five seeded members of staff who do not exist yet
    py -m approval_service setup     migrate, then seed

migrate needs APPROVAL_ADMIN_DATABASE_URL (an account that may create schemas and
roles) and APPROVAL_DB_PASSWORD, the service role's password. seed needs
APPROVAL_DATABASE_URL, which connects as that role, and the five first passwords,
STAFF_PASSWORD_USRRAPP001, STAFF_PASSWORD_USRRAPP002, STAFF_PASSWORD_USRRAV001,
STAFF_PASSWORD_USRASA001 and STAFF_PASSWORD_USRAUDIT001. Both are safe to run again:
migrate applies only what is missing, and seed leaves anyone who already exists as
they are.
"""

import argparse
import os
import sys
from collections.abc import Mapping, Sequence

import psycopg
from psycopg_pool import PoolTimeout

from approval_service.config import ConfigError, staff_passwords
from approval_service.errors import StoreUnavailable
from approval_service.migrate import migrate
from approval_service.postgres import PostgresStore
from approval_service.staff import SEED_STAFF, seed
from approval_service.store import utc_now


def main(
    argv: Sequence[str] | None = None, environ: Mapping[str, str] | None = None
) -> int:
    parser = argparse.ArgumentParser(prog="python -m approval_service")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (
        ("migrate", "create or update the approvals schema and the service's role"),
        ("seed", "create the five seeded members of staff who do not exist yet"),
        ("setup", "migrate, then seed"),
    ):
        commands.add_parser(name, help=text)
    args = parser.parse_args(argv)
    env = os.environ if environ is None else environ
    try:
        if args.command in ("migrate", "setup"):
            _migrate(env)
        if args.command in ("seed", "setup"):
            _seed(env)
    except (
        ConfigError,
        StoreUnavailable,
        ValueError,
        psycopg.Error,
        PoolTimeout,
    ) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


def _migrate(env: Mapping[str, str]) -> None:
    admin_url = env.get("APPROVAL_ADMIN_DATABASE_URL", "")
    password = env.get("APPROVAL_DB_PASSWORD", "")
    if not admin_url or not password:
        raise ConfigError(
            "migrate needs APPROVAL_ADMIN_DATABASE_URL and APPROVAL_DB_PASSWORD"
        )
    applied = migrate(admin_url, password)
    print(
        f"Applied {len(applied)} migration(s)"
        + (f": {', '.join(applied)}" if applied else "")
    )


def _seed(env: Mapping[str, str]) -> None:
    url = env.get("APPROVAL_DATABASE_URL", "")
    if not url:
        raise ConfigError("seed needs APPROVAL_DATABASE_URL")
    passwords = staff_passwords(env)
    store = PostgresStore.connect(url, wait=True)
    try:
        created = seed(store, passwords, now=utc_now())
    finally:
        store.close()
    kept = [person.staff_id for person in SEED_STAFF if person.staff_id not in created]
    print(
        f"Created {len(created)} member(s) of staff"
        + (f": {', '.join(created)}" if created else "")
        + (f". Already there: {', '.join(kept)}" if kept else "")
    )


if __name__ == "__main__":
    sys.exit(main())
