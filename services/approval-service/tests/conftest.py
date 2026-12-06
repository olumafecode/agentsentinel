"""Fixtures for the approval service's tests.

Most tests run against the in-memory store. The tests marked with the ``store``
fixture run against both stores; the PostgreSQL one needs a server and an account
that can create databases, given as AUDIT_TEST_DATABASE_URL (CI starts one), and
each test gets a fresh database. Without it those runs are skipped.

Time is a fake clock the tests move forward, so nothing waits for real minutes to
pass. Password hashing is made cheap for speed, except in test_passwords.py, which
checks the real cost.
"""

import os
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from approval_service import passwords
from approval_service.config import Settings
from approval_service.main import SERVICE_KEY_HEADER, create_app
from approval_service.migrate import SERVICE_ROLE, migrate
from approval_service.postgres import PostgresStore
from approval_service.staff import SEED_STAFF, seed
from approval_service.store import MemoryStore
from sentinel_contracts import HeldAction

ADMIN_URL = os.environ.get("AUDIT_TEST_DATABASE_URL")
SERVICE_PASSWORD = "approval-password-for-tests-only"
SERVICE_KEY = "service-key-for-tests-only-0123456789"
TOKEN_KEY = "staff-token-key-for-tests-only-0123456789"
START = datetime(2027, 1, 15, 9, 0, tzinfo=UTC)

MAKER, CHECKER, ANALYST, ADMIN, AUDITOR = (person.staff_id for person in SEED_STAFF)
PASSWORDS = {
    MAKER: "maker-password-01",
    CHECKER: "checker-password-01",
    ANALYST: "analyst-password-01",
    ADMIN: "admin-password-0001",
    AUDITOR: "auditor-password-01",
}


class Clock:
    """A clock that only moves when a test moves it."""

    def __init__(self, now: datetime = START) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> None:
        self.now += timedelta(**delta)


class Database:
    def __init__(self, name: str) -> None:
        self.admin_url = make_conninfo(ADMIN_URL, dbname=name)
        self.service_url = make_conninfo(
            ADMIN_URL, dbname=name, user=SERVICE_ROLE, password=SERVICE_PASSWORD
        )

    @property
    def service_url_form(self) -> str:
        """The service's connection as a postgresql:// URL, the form the settings take."""
        info = conninfo_to_dict(self.service_url)
        return (
            f"postgresql://{info['user']}:{info['password']}@{info.get('host', 'localhost')}"
            f":{info.get('port', 5432)}/{info['dbname']}"
        )

    def admin(self) -> psycopg.Connection:
        return psycopg.connect(self.admin_url, autocommit=True)

    def service(self) -> psycopg.Connection:
        return psycopg.connect(self.service_url, autocommit=True)


@pytest.fixture(autouse=True)
def cheap_password_hashing(request, monkeypatch):
    if request.module.__name__.rsplit(".", 1)[-1] != "test_passwords":
        monkeypatch.setattr(passwords, "COST", 2**8)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def settings():
    return Settings(
        service_key=SERVICE_KEY,
        staff_token_key=TOKEN_KEY,
        lapse_minutes=60,
        staff_passwords=PASSWORDS,
    )


@pytest.fixture
def database():
    """A new, empty database, dropped after the test. Skips without a server."""
    if not ADMIN_URL:
        pytest.skip("set AUDIT_TEST_DATABASE_URL to run the PostgreSQL tests")
    name = f"approval_test_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    yield Database(name)
    with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
        conn.execute(
            sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name))
        )


@pytest.fixture
def migrated(database):
    migrate(database.admin_url, SERVICE_PASSWORD)
    return database


@pytest.fixture(params=["memory", "postgres"])
def store(request, clock):
    """Each store, with the five seeded members of staff."""
    if request.param == "memory":
        kept = MemoryStore()
    else:
        database = request.getfixturevalue("migrated")
        kept = PostgresStore.connect(database.service_url, wait=True)
    seed(kept, PASSWORDS, now=clock())
    yield kept
    kept.close()


@pytest.fixture
def empty_store():
    return MemoryStore()


@pytest.fixture
def make_action():
    """Build a HeldAction; keyword arguments replace parts of the held call."""

    def build(
        tool="issue_refund",
        held_at=START,
        reason="Refunds above 200.00 USD need a person's approval.",
        reason_codes=("REFUND_OVER_LIMIT",),
        risk=None,
        **changes,
    ) -> HeldAction:
        arguments = {
            "issue_refund": {
                "account_id": "ACC-00001234",
                "amount": "450.00",
                "original_transaction_id": "TXN-0000000042",
                "reason": "Order never arrived",
            },
            "update_address": {
                "customer_id": "CUS-000123",
                "address": "12 Harbour Lane, Port Elm",
            },
        }[tool]
        request = {
            "correlation_id": str(uuid.uuid4()),
            "session_id": "SES-00000001",
            "agent_id": "AGT-001",
            "customer_scope": "CUS-000123",
            "task_type": "refund_request"
            if tool == "issue_refund"
            else "profile_update",
            "tool_name": tool,
            "arguments": arguments,
            "provenance_labels": dict.fromkeys(arguments, "system"),
            "requested_at": held_at - timedelta(seconds=1),
            **changes,
        }
        return HeldAction.model_validate(
            {
                "request": request,
                "reason": reason,
                "reason_codes": list(reason_codes),
                "risk": risk,
                "held_at": held_at,
            }
        )

    return build


class Api:
    """A test client for the service, with a signed-in token per member of staff."""

    def __init__(self, client: TestClient, clock: Clock) -> None:
        self.client = client
        self.clock = clock
        self._tokens: dict[str, str] = {}

    def sign_in(self, staff_id: str, password: str | None = None):
        return self.client.post(
            "/v1/staff/sign-in",
            json={"staff_id": staff_id, "password": password or PASSWORDS[staff_id]},
        )

    def auth(self, staff_id: str) -> dict[str, str]:
        if staff_id not in self._tokens:
            response = self.sign_in(staff_id)
            assert response.status_code == 200, response.text
            self._tokens[staff_id] = response.json()["token"]
        return {"Authorization": f"Bearer {self._tokens[staff_id]}"}

    def forget(self, staff_id: str) -> None:
        self._tokens.pop(staff_id, None)

    def get(self, path: str, as_: str, **kwargs):
        return self.client.get(path, headers=self.auth(as_), **kwargs)

    def post(self, path: str, as_: str, **kwargs):
        return self.client.post(path, headers=self.auth(as_), **kwargs)

    def hold(self, action: HeldAction):
        return self.client.post(
            "/v1/held",
            content=action.model_dump_json(),
            headers={
                SERVICE_KEY_HEADER: SERVICE_KEY,
                "Content-Type": "application/json",
            },
        )

    def held(self, action: HeldAction) -> str:
        response = self.hold(action)
        assert response.status_code == 201, response.text
        return response.json()["approval_id"]

    def gateway(self, method: str, path: str, **kwargs):
        return self.client.request(
            method, path, headers={SERVICE_KEY_HEADER: SERVICE_KEY}, **kwargs
        )

    def review(self, approval_id: str, decision: str = "proceed", as_: str = MAKER):
        return self.post(
            f"/v1/approvals/{approval_id}/review",
            as_,
            json={"decision": decision, "comment": "The order was never delivered."},
        )

    def decide(self, approval_id: str, decision: str = "approve", as_: str = CHECKER):
        return self.post(
            f"/v1/approvals/{approval_id}/decision",
            as_,
            json={"decision": decision, "comment": "The amount matches the purchase."},
        )


@pytest.fixture
def make_api(settings, clock):
    """Build the service and a client for it, on ``store`` (by default a seeded
    memory store), or with the store its settings choose when ``own_store``."""

    def build(store=None, *, own_store=False, **changes):
        if own_store:
            store = None
        elif store is None:
            store = _seeded_memory(clock)
        app = create_app(replace(settings, **changes), store=store, clock=clock)
        return Api(TestClient(app), clock)

    return build


@pytest.fixture
def seed_staff(clock):
    """Add the five seeded members of staff, with the test passwords, to a store."""

    def add(store):
        return seed(store, PASSWORDS, now=clock())

    return add


@pytest.fixture
def api(make_api):
    return make_api()


def _seeded_memory(clock: Clock) -> MemoryStore:
    kept = MemoryStore()
    seed(kept, PASSWORDS, now=clock())
    return kept
