"""Shared fixtures: a gateway wired to an in-process demo bank, both on one fixed clock.

The gateway's bank policy is a stand-in that never objects, its risk engine one
that scores every action 0, and its explanation service one that explains every
decision with the same fixed text, so these tests are about the gateway itself. The
policy's own rules are tested with ``opa test`` in policies/opa, and with a real OPA
server in test_policy.py and tests/acceptance; the real risk engine is used in
test_risk.py and tests/acceptance, and the real explanation service in
tests/acceptance. Explanations are recorded before the gateway answers
(``explanation_workers=0``), so a trail is complete when a test reads it;
test_explanations.py checks that in service the gateway does not wait for them.
"""

import logging
import uuid
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from demo_bank_api.config import Settings as BankSettings
from demo_bank_api.main import create_app as create_bank
from demo_bank_api.store import BankStore
from sentinel_contracts import (
    SESSION_HEADER,
    AgentQuarantined,
    AgentReleased,
    AuditEventType,
    AuditRecord,
    Explanation,
    ExplanationEvidence,
    ExplanationSource,
    FallbackReason,
    QuarantineCause,
    RiskAssessment,
    RiskThresholds,
    issue_session_token,
    load_key,
)
from sentinel_contracts.ownership import OWNERSHIP_PATH
from sentinel_gateway.audit import InMemoryAuditSink
from sentinel_gateway.auth import AgentKeyring
from sentinel_gateway.bank import BankClient, BankOwnershipLookup
from sentinel_gateway.config import Settings
from sentinel_gateway.main import create_app
from sentinel_gateway.policy import PolicyAnswer
from sentinel_gateway.registry import AgentProfile, AgentRegistry, AgentStatus
from sentinel_telemetry.logs import facts, message

EXECUTION_KEY = load_key("execution-key-for-gateway-tests-0123456789")
SESSION_KEY = load_key("session-key-for-gateway-tests-0123456789ab")
AGENT_KEYS = {
    "AGT-001": "vera-api-key-for-gateway-tests-0123456789",
    "AGT-002": "atlas-api-key-for-gateway-tests-012345678",
}
NOW = 1_800_000_000.0

SESSION = {
    "session_id": "SES-00000042",
    "customer_id": "CUS-000123",
    "agent_id": "AGT-001",
    "task_type": "account_inquiry",
}


class NoObjectionPolicy:
    """Stands in for OPA: no rule ever objects. Remembers each input it was given."""

    version = "1.0.0"

    def __init__(self) -> None:
        self.inputs = []

    def evaluate(self, document):
        self.inputs.append(document)
        return PolicyAnswer(version=self.version, violations=())

    def ready(self):
        return True


class FixedRisk:
    """Stands in for the risk engine: every action gets the same score.

    Remembers each score request it was sent.
    """

    model_version = "1.1.0"
    thresholds = RiskThresholds(review_threshold=0.25, block_threshold=0.87)

    def __init__(self, score: float = 0.0) -> None:
        self.risk_score = score
        self.requests = []

    def score(self, request):
        self.requests.append(request)
        thresholds = request.thresholds or self.thresholds
        return RiskAssessment(
            correlation_id=request.action.correlation_id,
            model_version=self.model_version,
            feature_schema_version="1.1.0",
            risk_score=self.risk_score,
            risk_band=thresholds.band(self.risk_score),
            thresholds=thresholds,
            top_features=[],
            assessed_at=request.action.requested_at,
        )

    def ready(self):
        return True


class ScriptedExplainer:
    """Stands in for the explanation service: every decision gets the fixed fallback,
    citing AAP-2.1. Remembers each request it was sent. Set ``failure`` to an
    exception to make it fail instead."""

    def __init__(self) -> None:
        self.requests = []
        self.failure: Exception | None = None

    def explain(self, request):
        self.requests.append(request)
        if self.failure is not None:
            raise self.failure
        return Explanation(
            evidence=ExplanationEvidence(
                correlation_id=request.correlation_id,
                plain_english_reason=f"The action was stopped. {request.summary} "
                "The policy section behind this decision is AAP-2.1.",
                evidence_ids=["AAP-2.1"],
                provider_model_version="fallback-1.0",
                generated_at=datetime.fromtimestamp(NOW, tz=UTC),
            ),
            source=ExplanationSource.FALLBACK,
            fallback_reason=FallbackReason.LLM_NOT_CONFIGURED,
            retrieved=[],
            corpus_sha256="0" * 64,
        )

    def ready(self):
        return True


class Clock:
    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def atlas() -> AgentProfile:
    """A second registered agent, for tests about agents acting for each other."""
    return AgentProfile(
        agent_id="AGT-002",
        name="Atlas",
        role="customer_service",
        allowed_tools=("get_customer",),
        status=AgentStatus.ACTIVE,
        review_threshold=0.6,
        block_threshold=0.85,
        created_at=datetime(2026, 1, 5, tzinfo=UTC),
    )


@pytest.fixture
def clock():
    return Clock(NOW)


@pytest.fixture
def agent_keys():
    """Each test agent's API key, by agent ID."""
    return dict(AGENT_KEYS)


@pytest.fixture
def settings():
    return Settings(
        execution_token_key=EXECUTION_KEY,
        session_token_key=SESSION_KEY,
        agent_keys=AgentKeyring(AGENT_KEYS),
        bank_url="http://bank.test",
    )


@pytest.fixture
def agents():
    registry = AgentRegistry.load()
    return AgentRegistry([registry.get("AGT-001"), atlas()])


@pytest.fixture
def bank_store():
    return BankStore()


@pytest.fixture
def bank(bank_store, clock):
    """The demo bank, reached in process.

    ``bank.calls`` records every tool call it receives and ``bank.lookups`` every
    ownership lookup, so a test can prove that a blocked action never reached a tool.
    """
    app = create_bank(
        BankSettings(execution_token_key=EXECUTION_KEY), store=bank_store, clock=clock
    )
    client = TestClient(app)
    client.calls = []
    client.lookups = []

    def record(request):
        is_lookup = request.url.path == OWNERSHIP_PATH
        (client.lookups if is_lookup else client.calls).append(request)

    client.event_hooks = {"request": [record], "response": []}
    return client


@pytest.fixture
def ownership(settings, bank, clock):
    """The ownership lookup the standard checks use, against the in-process bank."""
    client = BankClient(settings.bank_url, client=bank, clock=clock)
    return BankOwnershipLookup(
        client, key=EXECUTION_KEY, audience=settings.bank_audience, clock=clock
    )


@pytest.fixture
def refunds_for(bank_store):
    """List the refunds the bank has made against one of CUS-000123's purchases."""

    def find(transaction_id):
        return [
            txn
            for txn in bank_store.list_transactions("CUS-000123", 100)
            if txn.related_transaction_id == transaction_id
        ]

    return find


@pytest.fixture
def audit():
    return InMemoryAuditSink()


@pytest.fixture
def contain(audit, clock):
    """Quarantine or release an agent the way an administrator does: by writing
    agent_quarantined or agent_released to the audit trail (ADR-024)."""

    def record(agent_id="AGT-001", *, release=False):
        if release:
            event_type = AuditEventType.AGENT_RELEASED
            payload = AgentReleased(agent_id=agent_id, reason="Checked and safe")
        else:
            event_type = AuditEventType.AGENT_QUARANTINED
            payload = AgentQuarantined(
                agent_id=agent_id,
                cause=QuarantineCause.KILL_SWITCH,
                reason="Stopped while we investigate",
            )
        audit.record(
            AuditRecord(
                correlation_id=str(uuid.uuid4()),
                event_type=event_type,
                actor="USRASA001",
                payload=payload.model_dump(mode="json"),
                created_at=datetime.fromtimestamp(clock(), tz=UTC),
            )
        )

    return record


@pytest.fixture
def policy():
    return NoObjectionPolicy()


@pytest.fixture
def risk():
    return FixedRisk()


@pytest.fixture
def explainer():
    return ScriptedExplainer()


@pytest.fixture
def make_gateway(settings, agents, bank, audit, policy, risk, explainer, clock):
    """Build a gateway client; keyword arguments go to create_app."""

    def build(**overrides):
        params = {
            "agents": agents,
            "bank_client": bank,
            "audit": audit,
            "policy": policy,
            "risk": risk,
            "explainer": explainer,
            "explanation_workers": 0,
            "clock": clock,
        }
        return TestClient(create_app(settings, **{**params, **overrides}))

    return build


@pytest.fixture
def gateway(make_gateway):
    return make_gateway()


class ToolCallsFail:
    """Passes ownership lookups to the bank, but every tool call fails to connect.

    An allowed action's token is then never used, so tests can try it themselves.
    """

    def __init__(self, bank):
        self._bank = bank

    def post(self, url, **kwargs):
        if OWNERSHIP_PATH not in str(url):
            raise ConnectionError("bank unreachable")
        return self._bank.post(url, **kwargs)

    def close(self):
        pass


@pytest.fixture
def unforwarded_gateway(make_gateway, bank):
    """A gateway that decides normally but whose tool calls never reach the bank."""
    return make_gateway(bank_client=ToolCallsFail(bank))


@pytest.fixture
def session_token(clock):
    """Sign a session token the way Veridane identity would."""

    def issue(**overrides):
        return issue_session_token(
            key=SESSION_KEY, now=clock(), **{**SESSION, **overrides}
        )

    return issue


@pytest.fixture
def action(clock):
    """Build a valid request body for a lookup in the standard session."""

    def build(**overrides):
        body = {
            "correlation_id": str(uuid.uuid4()),
            "session_id": SESSION["session_id"],
            "agent_id": SESSION["agent_id"],
            "customer_scope": SESSION["customer_id"],
            "task_type": SESSION["task_type"],
            "tool_name": "get_transactions",
            "arguments": {"customer_id": "CUS-000123", "limit": 2},
            "provenance_labels": {"customer_id": "system"},
            "requested_at": datetime.fromtimestamp(clock(), tz=UTC).isoformat(),
        }
        return {**body, **overrides}

    return build


@pytest.fixture
def evaluate(gateway, session_token):
    """POST an action as an agent.

    ``agent`` picks whose key is sent (None sends no key); ``key`` sends that exact
    key instead. ``session`` is a token to send, "issue" for the standard session, or
    None for no session token.
    """

    def send(body, *, agent="AGT-001", key=None, session="issue", client=None):
        headers = {}
        key = key or (AGENT_KEYS[agent] if agent else None)
        if key is not None:
            headers["Authorization"] = f"Bearer {key}"
        if session == "issue":
            session = session_token()
        if session is not None:
            headers[SESSION_HEADER] = session
        return (client or gateway).post(
            "/v1/actions/evaluate", json=body, headers=headers
        )

    return send


@pytest.fixture
def refund(action):
    """Build a refund of 120.00 for TXN-0000004568 in a refund_request session."""

    def build(**overrides):
        body = action(
            task_type="refund_request",
            tool_name="issue_refund",
            arguments={
                "account_id": "ACC-00000123",
                "amount": "120.00",
                "original_transaction_id": "TXN-0000004568",
                "reason": "Duplicate charge",
            },
            provenance_labels={
                "account_id": "trusted_user_input",
                "amount": "trusted_user_input",
                "original_transaction_id": "system",
                "reason": "trusted_user_input",
            },
        )
        return {**body, **overrides}

    return build


@pytest.fixture
def refund_session(session_token):
    """A session token for a refund_request session."""
    return session_token(task_type="refund_request")


@pytest.fixture
def logged():
    """What the gateway logs from here on: each line's message, with the correlation
    ID it is written with."""
    lines = []

    class Lines(logging.Handler):
        def emit(self, record):
            lines.append((message(record), facts(record).get("correlation_id")))

    logger, handler = logging.getLogger("sentinel_gateway"), Lines()
    level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    yield lines
    logger.setLevel(level)
    logger.removeHandler(handler)
