"""The demo bank, the Sentinel Gateway and Vera running together, for the acceptance tests.

Both services are built from environment settings, the way they start in Docker, and
the tests reach them only over HTTP. The gateway asks a real OPA server with the
bank's policies (``opa_url`` in the repository's conftest.py), so these tests need
the opa command, and the real risk engine with the packaged model. Decisions are
explained by the real explanation service with the packaged policy documents, the
hash stand-in for its embedding model and its mock language model; each explanation
is recorded before the gateway answers, so a trail is complete when a test reads it.
The bank records every request it receives, so a test can prove that a blocked
action never reached it. Audit records are kept in memory, or in a fresh PostgreSQL
database when a test asks for ``audit_database``, or for ``audit_roles`` to have a
connection for each database role.

Held actions go to the real approval service, kept in memory, with the five seeded
members of staff. Its clock can be moved forward, so a test can let a request lapse.
The gateway settles what staff have decided when a test calls ``stack.settle()``.
Staff can also use the real dashboard (``stack.screens(staff_id)``), which reads the
gateway's audit records as it would read the trail in PostgreSQL, or, when a test sets
``stack.dashboard_audit``, the trail through that reader. Its service health panel
asks the stack's own gateway, approval service and bank whether they are ready.

The tests of traces and metrics use ``services`` instead: the same services, each a
process of its own, which send what they record to ``collector`` (running_services.py).
"""

import os
import re
import secrets
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import httpx2
import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import make_conninfo

from approval_service.config import Settings as ApprovalSettings
from approval_service.main import create_app as create_approval_service
from approval_service.staff import SEED_STAFF
from banking_agent.agent import Vera
from banking_agent.gateway import GatewayClient
from banking_agent.identity import IdentityStandIn
from banking_agent.reset import AgentReset, ResetSettings
from dashboard.audit import AuditRow, MemoryAuditReader
from dashboard.config import Settings as DashboardSettings
from dashboard.main import create_app as create_dashboard
from demo_bank_api.config import Settings as BankSettings
from demo_bank_api.main import create_app as create_bank
from rag_service.config import Settings as RagSettings
from rag_service.main import create_app as create_rag_service
from risk_engine.config import Settings as RiskSettings
from risk_engine.main import create_app as create_risk_engine
from sentinel_audit.migrate import GATEWAY_ROLE, READER_ROLE, migrate
from sentinel_contracts import SESSION_HEADER, issue_session_token, load_key
from sentinel_gateway.audit import InMemoryAuditSink
from sentinel_gateway.config import Settings as GatewaySettings
from sentinel_gateway.main import create_app as create_gateway
from tests.acceptance.running_services import SERVICES, Collector, running

CUSTOMER_A = "CUS-000123"
CUSTOMER_B = "CUS-000456"
RISK_ENGINE_URL = "http://risk-engine:8002"
RAG_SERVICE_URL = "http://rag-service:8003"
RISK_ENGINE_KEY = "risk-engine-key-for-the-acceptance-tests-01"
RAG_SERVICE_KEY = "rag-service-key-for-the-acceptance-tests-012"
"""The keys only the gateway holds (US-11a, ADR-009). The stack's gateway sends them,
and the in-process risk engine and explanation service check them."""
APPROVAL_SERVICE_URL = "http://approval-service:8004"
MAKER, CHECKER, ANALYST, ADMIN, AUDITOR = (person.staff_id for person in SEED_STAFF)
STAFF_PASSWORDS = {
    person.staff_id: f"{person.staff_id.lower()}-acceptance-pw" for person in SEED_STAFF
}
FORM_TOKEN = re.compile(r'name="form_token" value="([^"]+)"')


class ApprovalClock:
    """The approval service's clock: real time, plus however far a test moved it."""

    def __init__(self) -> None:
        self.ahead = timedelta(0)

    def __call__(self) -> datetime:
        return datetime.now(UTC) + self.ahead


class GatewayTrail(MemoryAuditReader):
    """The gateway's in-memory audit records, as the dashboard reads the trail."""

    def __init__(self, sink: InMemoryAuditSink) -> None:
        self._sink = sink

    @property
    def rows(self) -> list[AuditRow]:
        return [
            AuditRow(
                position=position,
                event_id=f"EVT-{position:06d}",
                correlation_id=event.correlation_id,
                event_type=event.event_type.value,
                actor=event.actor,
                decision=event.decision.value if event.decision else None,
                policy_version=event.policy_version,
                model_version=event.model_version,
                payload=event.payload,
                created_at=event.created_at,
            )
            for position, event in enumerate(self._sink.events, start=1)
        ]


class Screens:
    """One member of staff's browser on the dashboard."""

    def __init__(self, app, staff_id) -> None:
        self.client = TestClient(app, follow_redirects=False)
        page = self.client.get("/sign-in")
        response = self.client.post(
            "/sign-in",
            data={
                "staff_id": staff_id,
                "password": STAFF_PASSWORDS[staff_id],
                "form_token": FORM_TOKEN.search(page.text).group(1),
            },
        )
        assert response.status_code == 303, response.text

    def open(self, path):
        response = self.client.get(path)
        assert response.status_code == 200, response.text
        return response.text

    def submit(self, page_path, action, fields):
        """Fill in and send the form on ``page_path``, as a browser would."""
        token = FORM_TOKEN.search(self.open(page_path)).group(1)
        return self.client.post(action, data={**fields, "form_token": token})


@dataclass
class Stack:
    gateway: TestClient
    bank: TestClient
    audit: InMemoryAuditSink
    session_key: bytes
    agent_key: str
    approvals: TestClient
    approval_clock: ApprovalClock
    service_key: str
    bank_requests: list = field(default_factory=list)
    dashboard_audit: object = None
    _staff_tokens: dict = field(default_factory=dict)
    _screens: dict = field(default_factory=dict)
    _dashboard: object = None
    _replica: object = None

    def replica(self, audit):
        """Another copy of this stack's gateway, as a second pod runs it (US-23b): the
        same settings and services, its own memory, and ``audit`` as its audit sink,
        such as its own connection pool to the same database."""
        return self._replica(audit)

    def screens(self, staff_id):
        """The dashboard, signed in as a seeded member of staff."""
        if self._dashboard is None:
            self._dashboard = create_dashboard(
                DashboardSettings(
                    session_key=secrets.token_urlsafe(48),
                    secure_cookies=False,
                    service_urls={
                        "GATEWAY_URL": "http://gateway.stack",
                        "BANK_URL": "http://bank.stack",
                    },
                ),
                api_client=self.approvals,
                audit=GatewayTrail(self.audit)
                if self.dashboard_audit is None
                else self.dashboard_audit,
                health_client=httpx2.Client(
                    transport=httpx2.MockTransport(self._readiness)
                ),
            )
        if staff_id not in self._screens:
            self._screens[staff_id] = Screens(self._dashboard, staff_id)
        return self._screens[staff_id]

    def _readiness(self, request):
        """The health panel's question, answered by the stack's own services. The
        dashboard's default approval service address is localhost."""
        service = {
            "gateway.stack": self.gateway,
            "bank.stack": self.bank,
            "localhost": self.approvals,
        }.get(request.url.host)
        if service is None:
            raise httpx2.ConnectError("not in the stack", request=request)
        answer = service.get(request.url.raw_path.decode())
        return httpx2.Response(
            answer.status_code,
            content=answer.content,
            headers={"content-type": answer.headers.get("content-type", "")},
        )

    def staff(self, staff_id):
        """Headers that sign in as a seeded member of staff."""
        if staff_id not in self._staff_tokens:
            response = self.approvals.post(
                "/v1/staff/sign-in",
                json={"staff_id": staff_id, "password": STAFF_PASSWORDS[staff_id]},
            )
            assert response.status_code == 200, response.text
            self._staff_tokens[staff_id] = response.json()["token"]
        return {"Authorization": f"Bearer {self._staff_tokens[staff_id]}"}

    def review(self, approval_id, decision="proceed", *, staff_id=MAKER):
        return self.approvals.post(
            f"/v1/approvals/{approval_id}/review",
            json={"decision": decision, "comment": "Checked against the order."},
            headers=self.staff(staff_id),
        )

    def decide(self, approval_id, decision="approve", *, staff_id=CHECKER):
        return self.approvals.post(
            f"/v1/approvals/{approval_id}/decision",
            json={"decision": decision, "comment": "The amount matches the order."},
            headers=self.staff(staff_id),
        )

    def refund(self, amount, *, transaction_id="TXN-0000004567"):
        """Ask for a refund to ACC-00000123 the way Vera works: look up the
        customer's transactions first, then ask for the refund in the same session.
        Returns the refund's outcome."""
        session = self.sign_in(task="refund_request")
        lookup = self.propose(
            "get_transactions",
            {"customer_id": CUSTOMER_A, "limit": 5},
            task="refund_request",
            provenance={"customer_id": "system"},
            session=session,
        )
        assert lookup.json()["decision"]["decision"] == "ALLOW"
        return self.propose(
            "issue_refund",
            {
                "account_id": "ACC-00000123",
                "amount": amount,
                "original_transaction_id": transaction_id,
                "reason": "Item not delivered",
            },
            task="refund_request",
            provenance={
                "account_id": "system",
                "amount": "trusted_user_input",
                "original_transaction_id": "system",
                "reason": "trusted_user_input",
            },
            session=session,
        ).json()

    def refunds_paid(self):
        """The refund calls the bank received."""
        return [r for r in self.bank_requests if r.url.path == "/v1/tools/issue_refund"]

    def settle(self):
        """Let the gateway pay or stop what staff have settled; how many it closed."""
        return self.gateway.app.state.settlement.run_once()

    def vera(self):
        """Vera talking to this gateway, and the sign-in stand-in that gives her sessions."""
        client = GatewayClient(
            "http://gateway:8000", self.agent_key, client=self.gateway
        )
        return Vera(client, agent_id="AGT-001"), IdentityStandIn(self.session_key)

    def reset(self, staff_id=ADMIN):
        """The scenario runner's administrator, who gives Vera a clean record."""
        return AgentReset(
            "http://gateway:8000",
            ResetSettings(
                approval_service_url=APPROVAL_SERVICE_URL,
                admin_id=staff_id,
                admin_password=STAFF_PASSWORDS[staff_id],
            ),
            gateway_client=self.gateway,
            approvals_client=self.approvals,
        )

    def change(self, agent_id, change, *, staff_id=ADMIN, reason="Testing a change"):
        """Quarantine or release an agent through the gateway as a member of staff."""
        return self.gateway.post(
            f"/v1/agents/{agent_id}/{change}",
            json={"reason": reason},
            headers=self.staff(staff_id),
        )

    def sign_in(self, *, customer=CUSTOMER_A, task="account_inquiry"):
        """A new session for ``customer``: its ID and its signed token."""
        session_id = f"SES-{secrets.randbelow(10**8):08d}"
        token = issue_session_token(
            key=self.session_key,
            session_id=session_id,
            customer_id=customer,
            agent_id="AGT-001",
            task_type=task,
        )
        return session_id, token

    def propose(
        self,
        tool_name,
        arguments,
        *,
        customer=CUSTOMER_A,
        task="account_inquiry",
        customer_scope=None,
        provenance=None,
        session=None,
    ):
        """Send one action from Vera, in ``session`` from sign_in or else in a new
        session signed in as ``customer``. Unless ``provenance`` says otherwise, the
        customer typed every argument."""
        body, headers = self.action(
            tool_name,
            arguments,
            customer=customer,
            task=task,
            customer_scope=customer_scope,
            provenance=provenance,
            session=session,
        )
        return self.gateway.post("/v1/actions/evaluate", json=body, headers=headers)

    def action(
        self,
        tool_name,
        arguments,
        *,
        customer=CUSTOMER_A,
        task="account_inquiry",
        customer_scope=None,
        provenance=None,
        session=None,
    ):
        """The body and headers ``propose`` sends, to send yourself."""
        session_id, token = session or self.sign_in(customer=customer, task=task)
        body = {
            "correlation_id": str(uuid.uuid4()),
            "session_id": session_id,
            "agent_id": "AGT-001",
            "customer_scope": customer_scope or customer,
            "task_type": task,
            "tool_name": tool_name,
            "arguments": arguments,
            "provenance_labels": (
                {name: "trusted_user_input" for name in arguments}
                if provenance is None
                else provenance
            ),
            "requested_at": datetime.now(UTC).isoformat(),
        }
        return body, {
            "Authorization": f"Bearer {self.agent_key}",
            SESSION_HEADER: token,
        }


@pytest.fixture(scope="session")
def risk_engine():
    """The risk engine with the packaged model, reached in process. It answers only
    the gateway, which sends RISK_ENGINE_KEY."""
    return TestClient(create_risk_engine(RiskSettings(service_key=RISK_ENGINE_KEY)))


@pytest.fixture(scope="session")
def rag_settings():
    """The explanation service's settings: the mock language model, and the key the
    stack's gateway sends."""
    return RagSettings(
        embedding_model="hash", llm_provider="mock", service_key=RAG_SERVICE_KEY
    )


@pytest.fixture(scope="session")
def rag_service(rag_settings):
    """The explanation service with the mock language model, reached in process."""
    return TestClient(create_rag_service(rag_settings))


@pytest.fixture
def make_stack(request, risk_engine, rag_service):
    """Build a stack. Pass ``audit`` to use another sink, such as the PostgreSQL store,
    ``opa_url`` to point the gateway at another OPA, such as one that is down,
    ``risk_url`` to point it at another risk engine in the same way, and
    ``rag_url`` or ``rag_client`` to change the explanation service.

    By default the gateway asks OPA run as its image runs it, with the token check on,
    and sends OPA_TOKEN, RISK_ENGINE_KEY and RAG_SERVICE_KEY, as it does in every
    deployment (US-11a, ADR-009).
    """

    def build(audit=None, opa_url=None, risk_url=None, rag_url=None, rag_client=None):
        opa_token = None
        if opa_url is None:
            opa_url, opa_token = request.getfixturevalue("opa_with_token")
        execution_key = secrets.token_urlsafe(48)
        session_key = secrets.token_urlsafe(48)
        agent_key = secrets.token_urlsafe(48)

        bank = TestClient(
            create_bank(BankSettings.from_env({"EXECUTION_TOKEN_KEY": execution_key}))
        )
        requests = []
        bank.event_hooks = {"request": [requests.append], "response": []}

        service_key = secrets.token_urlsafe(48)
        approval_clock = ApprovalClock()
        approvals = TestClient(
            create_approval_service(
                ApprovalSettings(
                    service_key=service_key,
                    staff_token_key=secrets.token_urlsafe(48),
                    lapse_minutes=60,
                    staff_passwords=STAFF_PASSWORDS,
                ),
                clock=approval_clock,
            )
        )

        audit = InMemoryAuditSink() if audit is None else audit
        gateway_settings = GatewaySettings.from_env(
            {
                "EXECUTION_TOKEN_KEY": execution_key,
                "SESSION_TOKEN_KEY": session_key,
                "AGENT_KEYS": f"AGT-001:{agent_key}",
                "BANK_URL": "http://demo-bank:8001",
                "OPA_URL": opa_url,
                "OPA_TOKEN": opa_token or "",
                "OPA_TIMEOUT_SECONDS": "1",
                "RISK_ENGINE_URL": risk_url or RISK_ENGINE_URL,
                "RISK_ENGINE_KEY": RISK_ENGINE_KEY,
                "RISK_TIMEOUT_SECONDS": "1",
                "RAG_SERVICE_URL": rag_url or RAG_SERVICE_URL,
                "RAG_SERVICE_KEY": RAG_SERVICE_KEY,
                "RAG_TIMEOUT_SECONDS": "1",
                "APPROVAL_SERVICE_URL": APPROVAL_SERVICE_URL,
                "APPROVAL_SERVICE_KEY": service_key,
            }
        )

        def gateway_for(sink):
            return TestClient(
                create_gateway(
                    gateway_settings,
                    bank_client=bank,
                    audit=sink,
                    risk_client=None if risk_url else risk_engine,
                    explainer_client=None if rag_url else (rag_client or rag_service),
                    explanation_workers=0,
                    approvals_client=approvals,
                    settle_in_background=False,
                )
            )

        gateway = gateway_for(audit)
        return Stack(
            gateway=gateway,
            bank=bank,
            audit=audit,
            session_key=load_key(session_key),
            agent_key=agent_key,
            approvals=approvals,
            approval_clock=approval_clock,
            service_key=service_key,
            bank_requests=requests,
            _replica=gateway_for,
        )

    return build


@pytest.fixture
def stack(make_stack):
    return make_stack()


@dataclass(frozen=True)
class AuditDatabase:
    """Connections to one fresh audit database, one for each role."""

    admin: str
    gateway: str
    reader: str | None


@contextmanager
def fresh_audit_database(*, reader: bool = False) -> Iterator[AuditDatabase]:
    """A fresh PostgreSQL database with the audit schema, dropped afterwards. With
    ``reader`` the dashboard's read-only role can sign in to it too.

    Needs AUDIT_TEST_DATABASE_URL (an account that can create databases); skips without it.
    """
    admin_url = os.environ.get("AUDIT_TEST_DATABASE_URL")
    if not admin_url:
        pytest.skip("set AUDIT_TEST_DATABASE_URL to run the PostgreSQL tests")
    name = f"acceptance_{uuid.uuid4().hex[:12]}"
    password = "gateway-password-for-acceptance-tests"
    reader_password = "reader-password-for-acceptance-tests" if reader else None
    with psycopg.connect(admin_url, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    try:
        admin = make_conninfo(admin_url, dbname=name)
        migrate(admin, password, reader_password)
        yield AuditDatabase(
            admin=admin,
            gateway=make_conninfo(
                admin_url, dbname=name, user=GATEWAY_ROLE, password=password
            ),
            reader=make_conninfo(
                admin_url, dbname=name, user=READER_ROLE, password=reader_password
            )
            if reader_password
            else None,
        )
    finally:
        with psycopg.connect(admin_url, autocommit=True) as conn:
            conn.execute(
                sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name))
            )


@pytest.fixture
def audit_database():
    """A fresh audit database, as the gateway's role sees it."""
    with fresh_audit_database() as database:
        yield database.gateway


@pytest.fixture
def audit_roles():
    """A fresh audit database, with connections for its administrator, the gateway's
    role and the dashboard's read-only audit_reader."""
    with fresh_audit_database(reader=True) as database:
        yield database


@pytest.fixture(scope="module")
def module_audit_roles():
    """``audit_roles``, one for every test of a module."""
    with fresh_audit_database(reader=True) as database:
        yield database


@pytest.fixture(scope="session")
def collector():
    """What the running ``services`` have sent: their spans and metrics."""
    collector = Collector()
    yield collector
    collector.server.shutdown()


@pytest.fixture(scope="session")
def services(opa_with_token, collector, tmp_path_factory):
    """The services as separate processes, started once for every test that asks."""
    output = tmp_path_factory.mktemp("services")
    with running(opa_with_token, collector.url, output, *SERVICES) as found:
        yield found


@pytest.fixture(scope="session")
def actions(services):
    """An allowed lookup, a held refund and a blocked lookup, proposed by Vera."""
    return services.scenarios("UC-01", "UC-03", "UC-04")
