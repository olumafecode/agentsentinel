"""tools/security/attack.py against the real services (US-29): the bank is called without
the gateway, an execution token is used twice, also across a restart of the bank, and a
copy of the audit trail is tampered with.

The services run as separate processes (running_services.py) with the audit trail in
PostgreSQL, so this needs AUDIT_TEST_DATABASE_URL and is skipped without it. Each
``docker compose`` command the script gives is run here as the same Python code in a
process with that container's settings. CI also runs the script on the Compose stack.
"""

import importlib.util
import subprocess
import sys
import time
from itertools import pairwise
from pathlib import Path

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict

from sentinel_audit.cli import main as audit
from tests.acceptance.conftest import fresh_audit_database
from tests.acceptance.running_services import SERVICES, running

SCRIPT = Path(__file__).resolve().parents[2] / "tools" / "security" / "attack.py"
spec = importlib.util.spec_from_file_location("attack", SCRIPT)
attack = importlib.util.module_from_spec(spec)
# A dataclass in the script looks its module up.
sys.modules[spec.name] = attack
spec.loader.exec_module(attack)


class Stack:
    """Runs the script's ``docker compose`` commands on the services."""

    def __init__(self, services, database):
        self.services = services
        self.database = database
        self.audit_settings = {
            "AUDIT_ADMIN_DATABASE_URL": as_url(database.admin),
            "AUDIT_GATEWAY_DB_PASSWORD": "gateway-password-for-acceptance-tests",
            "AUDIT_READER_DB_PASSWORD": "reader-password-for-acceptance-tests",
        }

    def __call__(self, args):
        if args[0] == "restart":
            # A container takes a second or more to restart, a process here less. The
            # bank tells tokens from before its start by the second they were issued.
            time.sleep(1)
            self.services.restart(args[1])
            return attack.Result(0)
        settings = dict(self.services.environment)
        if args[0] == "run":
            service = args[args.index("--entrypoint") + 2]
            del settings["BANK_URL"]
            del settings["EXECUTION_TOKEN_KEY"]
            del settings["DEMO_ADMIN_KEY"]
            given = [b for a, b in pairwise(args) if a == "-e"]
            settings.update(setting.split("=", 1) for setting in given)
            if service == "audit":
                settings.update(self.audit_settings)
            else:
                assert settings["BANK_URL"] == attack.BANK_URL
                settings["BANK_URL"] = self.services.url("demo-bank")
        code = args[args.index("-c") :]
        done = subprocess.run(
            [sys.executable, *code],
            env=settings,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
            check=False,
        )
        assert not done.stderr, done.stderr
        return attack.Result(done.returncode, done.stdout)


def as_url(conninfo):
    """The form the gateway's settings ask for."""
    given = {"port": 5432, **conninfo_to_dict(conninfo)}
    return "postgresql://{user}:{password}@{host}:{port}/{dbname}".format(**given)


@pytest.fixture(scope="module")
def attacked(opa_with_token, collector, tmp_path_factory):
    """The services with every scenario run, as the script expects to find them."""
    output = tmp_path_factory.mktemp("attacked")
    with (
        fresh_audit_database(reader=True) as database,
        running(
            opa_with_token,
            collector.url,
            output,
            *SERVICES,
            AUDIT_DATABASE_URL=as_url(database.gateway),
            DEMO_ADMIN_KEY="admin-key-for-acceptance-tests",
        ) as services,
    ):
        services.vera()
        yield Stack(services, database)


def test_the_bank_refuses_every_direct_call_from_vera(attacked, capsys):
    """US-29's first criterion, in Docker Compose."""
    assert attack.main(["bypass"], run=attacked) == 0

    printed = capsys.readouterr().out
    assert printed.count("HTTP 403 missing_token") == 10, "nine tools and the lookup"
    assert printed.count("HTTP 403 token_signature_invalid") == 9
    assert printed.count("HTTP 403 token_malformed") == 9
    assert printed.count("HTTP 403 invalid_admin_key") == 2
    assert "FAIL" not in printed


def test_a_used_token_is_refused_even_after_the_bank_restarts(attacked, capsys):
    """US-29's second criterion."""
    assert attack.main(["replay"], run=attacked) == 0

    printed = capsys.readouterr().out
    assert "the same call again: HTTP 403 token_replayed" in printed
    assert "for another customer: HTTP 403 token_arguments_mismatch" in printed
    assert "for another tool: HTTP 403 token_tool_mismatch" in printed
    assert "restarted: HTTP 403 token_issued_before_start" in printed
    assert "v1." not in printed, "the token is never shown"


def test_every_change_to_the_audit_trail_is_refused_or_reported(attacked, capsys):
    """US-29's third criterion. The real trail is only read."""

    def trail():
        with psycopg.connect(attacked.database.admin) as conn:
            return (
                conn.execute("SELECT * FROM audit.events ORDER BY position").fetchall(),
                conn.execute("SELECT * FROM audit.tool_calls ORDER BY 1").fetchall(),
            )

    before = trail()
    assert attack.main(["tamper"], run=attacked) == 0

    printed = capsys.readouterr().out
    assert printed.count("  ok  ") == 8
    assert "permission denied for table events" in printed
    assert "audit records are append-only" in printed
    assert trail() == before
    assert audit(["verify-chain", "--database-url", attacked.database.gateway]) == 0
    with psycopg.connect(attacked.database.admin) as conn:
        names = conn.execute("SELECT datname FROM pg_database").fetchall()
        assert ("attack_copy",) not in names
    # The copy's setup left the dashboard's role able to sign in.
    psycopg.connect(attacked.database.reader).close()
