"""Fixtures for the dashboard's tests.

The dashboard talks to the real approval service, in the same process with its
in-memory store and the five seeded members of staff. The audit trail is an
in-memory reader, except in test_audit.py, which reads PostgreSQL as audit_reader
(set AUDIT_TEST_DATABASE_URL).

Test modules take their helpers from these fixtures rather than importing this
file, which the repository's root conftest.py would shadow.
"""

import os
import re
import uuid
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

import httpx2
import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from approval_service import passwords
from approval_service.config import Settings as ApprovalSettings
from approval_service.main import SERVICE_KEY_HEADER
from approval_service.main import create_app as create_approval_service
from approval_service.staff import SEED_STAFF
from dashboard.audit import AuditRow, AuditUnavailable, MemoryAuditReader
from dashboard.config import Settings
from dashboard.main import create_app
from sentinel_audit.migrate import migrate
from sentinel_contracts import HeldAction

SERVICE_KEY = "service-key-for-dashboard-tests-0123456789"
SESSION_KEY = "session-key-for-dashboard-tests-0123456789"
PASSWORDS = {
    person.staff_id: f"{person.staff_id.lower()}-dashboard-pw" for person in SEED_STAFF
}
GATEWAY_PASSWORD = "gateway-password-for-tests-only"
READER_PASSWORD = "reader-password-for-tests-only"
_FORM_TOKEN = re.compile(r'name="form_token" value="([^"]+)"')


@pytest.fixture(autouse=True)
def cheap_password_hashing(monkeypatch):
    monkeypatch.setattr(passwords, "COST", 2**8)


class Desk:
    """The approval service, and the gateway's side of it."""

    def __init__(self) -> None:
        self.ahead = timedelta(0)
        """How far the approval service's clock runs ahead of the real one."""
        self.client = TestClient(
            create_approval_service(
                ApprovalSettings(
                    service_key=SERVICE_KEY,
                    staff_token_key="staff-token-key-for-dashboard-tests-012",
                    lapse_minutes=60,
                    staff_passwords=PASSWORDS,
                ),
                clock=lambda: datetime.now(UTC) + self.ahead,
            )
        )

    def hold(self, tool="issue_refund", reason_codes=("REFUND_OVER_LIMIT",), risk=None):
        """Hold an action as the gateway does; returns (approval ID, correlation ID)."""
        correlation_id = str(uuid.uuid4())
        now = datetime.now(UTC) + self.ahead
        arguments = {
            "issue_refund": {
                "account_id": "ACC-00000123",
                "amount": "750.00",
                "original_transaction_id": "TXN-0000004567",
                "reason": "Item not delivered",
            },
            "update_address": {
                "customer_id": "CUS-000123",
                "address": "12 Harbour Lane, Port Elm",
            },
        }[tool]
        action = HeldAction.model_validate(
            {
                "request": {
                    "correlation_id": correlation_id,
                    "session_id": "SES-00000042",
                    "agent_id": "AGT-001",
                    "customer_scope": "CUS-000123",
                    "task_type": "refund_request"
                    if tool == "issue_refund"
                    else "profile_update",
                    "tool_name": tool,
                    "arguments": arguments,
                    "provenance_labels": dict.fromkeys(arguments, "system"),
                    "requested_at": now - timedelta(seconds=1),
                },
                "reason": "Refunds above 200.00 USD need a person's approval."
                if tool == "issue_refund"
                else "The risk model rates this action as unusual.",
                "reason_codes": list(reason_codes),
                "risk": risk
                if risk is None
                else risk | {"correlation_id": correlation_id},
                "held_at": now,
            }
        )
        response = self.client.post(
            "/v1/held",
            content=action.model_dump_json(),
            headers={
                SERVICE_KEY_HEADER: SERVICE_KEY,
                "Content-Type": "application/json",
            },
        )
        assert response.status_code == 201, response.text
        return response.json()["approval_id"], correlation_id

    def close(self, approval_id, outcome, reason_codes):
        """Record what the gateway did with a settled request."""
        response = self.client.post(
            f"/v1/held/{approval_id}/closure",
            json={
                "outcome": outcome,
                "reason_codes": list(reason_codes),
                "closed_at": (datetime.now(UTC) + self.ahead).isoformat(),
            },
            headers={SERVICE_KEY_HEADER: SERVICE_KEY},
        )
        assert response.status_code == 200, response.text


class Browser:
    """A member of staff's browser on the dashboard."""

    def __init__(self, app, *, https=False) -> None:
        self.app = app
        self.client = TestClient(
            app,
            base_url="https://testserver" if https else "http://testserver",
            follow_redirects=False,
        )

    @staticmethod
    def token_in(html):
        """The form token on a page."""
        return _FORM_TOKEN.search(html).group(1)

    def another(self):
        """A second browser on the same dashboard."""
        return Browser(self.app)

    def sign_in(self, staff_id, password=None, *, token=None):
        page = self.client.get("/sign-in")
        return self.client.post(
            "/sign-in",
            data={
                "staff_id": staff_id,
                "password": PASSWORDS[staff_id] if password is None else password,
                "form_token": token or self.token_in(page.text),
            },
        )

    def get(self, path, **kwargs):
        return self.client.get(path, **kwargs)

    def post(self, path, fields):
        return self.client.post(path, data=fields)

    def submit(self, page_path, action, fields):
        """Open ``page_path``, then post ``fields`` to ``action`` with the page's
        form token, as a browser submitting the form would."""
        page = self.client.get(page_path)
        assert page.status_code == 200, page.text
        return self.post(action, {**fields, "form_token": self.token_in(page.text)})


class Trail(MemoryAuditReader):
    """An audit trail in memory, with a way to add events."""

    def add(self, position, correlation_id, event_type, payload=None, **changes):
        self.rows.append(
            AuditRow(
                position=position,
                event_id=f"EVT-{position:06d}",
                correlation_id=correlation_id,
                event_type=event_type,
                actor=changes.get("actor", "sentinel-gateway"),
                decision=changes.get("decision"),
                policy_version=changes.get("policy_version"),
                model_version=changes.get("model_version"),
                payload=payload or {},
                created_at=changes.get(
                    "created_at", datetime(2027, 1, 15, 9, 0, tzinfo=UTC)
                ),
                previous_event_hash=changes.get("previous_event_hash"),
                event_hash=changes.get("event_hash"),
            )
        )

    def open_incident(
        self,
        position,
        *,
        severity="critical",
        kind="quarantine",
        summary="Vera (AGT-001) quarantined by USRASA001 with the kill switch",
        correlation_id=None,
        agent_id="AGT-001",
        actor="USRASA001",
    ):
        """Write an incident_opened event; returns the incident's ID."""
        correlation_id = correlation_id or str(uuid.uuid4())
        self.add(
            position,
            correlation_id,
            "incident_opened",
            {
                "agent_id": agent_id,
                "kind": kind,
                "severity": severity,
                "summary": summary,
                "correlation_ids": [correlation_id],
            },
            actor=actor,
        )
        return f"INC-{position:06d}"

    def close_incident(
        self,
        position,
        incident_id,
        *,
        agent_id="AGT-001",
        reason="Checked and safe",
        actor="USRASA001",
    ):
        self.add(
            position,
            str(uuid.uuid4()),
            "incident_closed",
            {"incident_id": incident_id, "agent_id": agent_id, "reason": reason},
            actor=actor,
            created_at=datetime(2027, 1, 15, 9, 30, tzinfo=UTC),
        )


class FailingTrail(MemoryAuditReader):
    """An audit trail that cannot be read."""

    def events(self, **_):
        raise AuditUnavailable("down")

    def explanations(self, correlation_id):
        raise AuditUnavailable("down")

    def incidents(self, **_):
        raise AuditUnavailable("down")

    def incident(self, incident_id):
        raise AuditUnavailable("down")

    def decisions(self, **_):
        raise AuditUnavailable("down")

    def agents(self):
        raise AuditUnavailable("down")

    def ready(self):
        return False


@pytest.fixture
def staff_ids():
    """The seeded staff IDs: maker, checker, analyst and administrator."""
    return tuple(person.staff_id for person in SEED_STAFF)


@pytest.fixture
def desk():
    return Desk()


@pytest.fixture
def audit():
    return Trail()


@pytest.fixture
def failing_audit():
    return FailingTrail()


@pytest.fixture
def settings():
    return Settings(
        session_key=SESSION_KEY,
        secure_cookies=False,
        service_urls={
            "GATEWAY_URL": "http://gateway.test",
            "OPA_URL": "http://opa.test",
            "RISK_ENGINE_URL": "http://risk-engine.test",
            "RAG_SERVICE_URL": "http://rag-service.test",
            "BANK_URL": "http://bank.test",
        },
    )


class Services:
    """Stand-ins for the other services' readiness, for the health panel. Every
    service is ready unless ``answers`` says otherwise for its host: a status and a
    body, or an exception to raise."""

    def __init__(self):
        self.answers = {}
        self.asked = []

    def answer(self, request):
        self.asked.append(str(request.url))
        found = self.answers.get(request.url.host, (200, {"status": "ready"}))
        if isinstance(found, Exception):
            raise found
        status, body = found
        return httpx2.Response(status, json=body)

    @property
    def client(self):
        return httpx2.Client(transport=httpx2.MockTransport(self.answer))


@pytest.fixture
def services():
    return Services()


@pytest.fixture
def make_app(settings, desk, audit, services):
    """A dashboard on ``desk``; pass settings or create_app's options to change it."""

    def build(changed_settings=None, **changes):
        options = {
            "api_client": desk.client,
            "audit": audit,
            "health_client": services.client,
        } | changes
        return create_app(changed_settings or settings, **options)

    return build


@pytest.fixture
def open_browser():
    """Opens a browser on a dashboard app."""
    return Browser


@pytest.fixture
def browser(make_app):
    """A browser on a dashboard; sign in with ``browser.sign_in(staff_id)``."""
    return Browser(make_app())


@pytest.fixture
def signed_in(make_app):
    """A signed-in browser per member of staff, all on one dashboard."""
    app = make_app()
    browsers = {}

    def get(staff_id):
        if staff_id not in browsers:
            browsers[staff_id] = Browser(app)
            response = browsers[staff_id].sign_in(staff_id)
            assert response.status_code == 303, response.text
        return browsers[staff_id]

    return get


@pytest.fixture
def audit_database():
    """A migrated audit database and the URLs of its roles; skips without one."""
    admin_url = os.environ.get("AUDIT_TEST_DATABASE_URL")
    if not admin_url:
        pytest.skip("set AUDIT_TEST_DATABASE_URL to run the PostgreSQL tests")
    name = f"dashboard_test_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(admin_url, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    url = make_conninfo(admin_url, dbname=name)
    migrate(url, GATEWAY_PASSWORD, READER_PASSWORD)
    reader = conninfo_to_dict(
        make_conninfo(url, user="audit_reader", password=READER_PASSWORD)
    )
    yield {
        "gateway": make_conninfo(
            url, user="sentinel_gateway", password=GATEWAY_PASSWORD
        ),
        "reader": make_conninfo(**reader),
        "reader_url": (
            f"postgresql://audit_reader:{quote(READER_PASSWORD)}"
            f"@{reader.get('host', 'localhost')}:{reader.get('port', 5432)}"
            f"/{reader['dbname']}"
        ),
    }
    with psycopg.connect(admin_url, autocommit=True) as conn:
        conn.execute(
            sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name))
        )
