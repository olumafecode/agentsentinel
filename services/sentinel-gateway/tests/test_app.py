"""Health, documentation, start-up checks and held actions."""

import threading
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from sentinel_contracts import Decision, ReasonCode
from sentinel_gateway.checks import Check, Stage, objection
from sentinel_gateway.config import ConfigError
from sentinel_gateway.main import create_app
from sentinel_gateway.pipeline import default_checks
from sentinel_gateway.registry import AgentRegistry
from sentinel_telemetry import readiness


class LargeRefundRule(Check):
    """Stands in for the US-03 rule: every refund needs a person's approval."""

    name = "large_refund"
    stage = Stage.MANDATORY_REVIEW

    def evaluate(self, context, earlier):
        return objection(
            Decision.HUMAN_REVIEW,
            ReasonCode.REFUND_OVER_LIMIT,
            summary="Refunds need a person's approval.",
        )


class Approvals:
    def __init__(self, approval_id="APR-000007"):
        self.approval_id = approval_id
        self.requests = []

    def request_approval(self, request, verdict):
        self.requests.append((request.correlation_id, verdict.reasons))
        if isinstance(self.approval_id, Exception):
            raise self.approval_id
        return self.approval_id

    def ready(self):
        return True


def test_liveness_and_readiness(gateway):
    assert gateway.get("/healthz").json() == {"status": "ok"}
    assert gateway.get("/readyz").json() == {
        "status": "ready",
        "audit": "ready",
        "decisions": "ready",
        "policy": "ready",
        "risk": "ready",
        "explanations": "ready",
        "bank": "ready",
        "approvals": "not_configured",
        "agents": 2,
        "tools": 9,
        "checks": [
            "context_binding",
            "agent_status",
            "request_freshness",
            "known_tool",
            "bank_policy",
            "customer_scope",
            "repeated_violations",
            "risk_model",
        ],
    }


def test_the_gateway_is_not_ready_while_the_audit_trail_is_down(make_gateway):
    class DownAudit:
        def record(self, event):
            raise ConnectionError("database down")

        def ready(self):
            return False

    gateway = make_gateway(audit=DownAudit())

    response = gateway.get("/readyz")

    assert response.status_code == 503
    assert response.json()["status"] == "not_ready"
    assert response.json()["audit"] == "unavailable"
    assert gateway.get("/healthz").status_code == 200


class Answers:
    """A dependency that is ready once ``wait`` returns."""

    def __init__(self, wait):
        self.wait = wait

    def ready(self):
        self.wait()
        return True


def test_readiness_asks_every_dependency_at_once(make_gateway, monkeypatch):
    """Each of the three answers only when all three have been asked."""
    monkeypatch.setattr(readiness, "ANSWER_SECONDS", 30)
    together = Answers(threading.Barrier(3, timeout=10).wait)
    gateway = make_gateway(risk=together, explainer=together, policy=together)

    response = gateway.get("/readyz")

    assert response.status_code == 200
    body = response.json()
    assert (body["policy"], body["risk"], body["explanations"]) == ("ready",) * 3


def test_readiness_does_not_wait_for_a_dependency_that_never_answers(make_gateway):
    """Had it waited, the policy would be ready. That the wait is shorter than a health
    check's is in tests/test_compose_settings.py."""
    ended = threading.Event()
    gateway = make_gateway(policy=Answers(lambda: ended.wait(60)))

    try:
        response = gateway.get("/readyz")
    finally:
        ended.set()

    assert response.status_code == 503
    assert response.json()["policy"] == "unavailable"


def test_readiness_reports_the_bank_without_depending_on_it(unforwarded_gateway):
    response = unforwarded_gateway.get("/readyz")

    assert response.status_code == 200
    assert response.json()["status"] == "ready"
    assert response.json()["bank"] == "unavailable"


def test_an_action_that_cannot_be_audited_is_named_in_the_log(
    make_gateway, evaluate, action, logged
):
    class DownAudit:
        def record(self, event):
            raise ConnectionError("no route to 10.0.0.7")

    body = action()
    response = evaluate(body, client=make_gateway(audit=DownAudit()))

    assert response.status_code == 503
    ((line, correlation_id),) = logged
    assert correlation_id == body["correlation_id"]
    assert line == (
        "action refused because the audit trail is unavailable: "
        "AuditUnavailable from ConnectionError"
    )


def test_a_sink_the_gateway_opened_is_closed_on_shutdown(
    settings, agents, bank, monkeypatch
):
    url = "postgresql://sentinel_gateway:secret@postgres:5432/agentsentinel"
    closed = []

    class FakeStore:
        @classmethod
        def connect(cls, database_url):
            assert database_url == url
            return cls()

        def record(self, event):
            pass

        def close(self):
            closed.append(True)

    monkeypatch.setattr("sentinel_gateway.main.AuditStore", FakeStore)

    with TestClient(
        create_app(
            replace(settings, audit_database_url=url), agents=agents, bank_client=bank
        )
    ):
        assert closed == []

    assert closed == [True]


def test_the_api_documentation_describes_the_request_and_every_reference_resolves(
    gateway,
):
    schema = gateway.get("/openapi.json").json()
    operation = schema["paths"]["/v1/actions/evaluate"]["post"]
    components = schema["components"]["schemas"]

    assert operation["requestBody"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/ProtectedActionRequest"
    }
    assert operation["security"] == [{"AgentKey": []}]
    assert schema["components"]["securitySchemes"]["AgentKey"]["scheme"] == "bearer"
    assert "provenance_labels" in components["ProtectedActionRequest"]["properties"]

    def references(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "$ref":
                    yield value
                else:
                    yield from references(value)
        elif isinstance(node, list):
            for item in node:
                yield from references(item)

    for ref in references(schema):
        assert ref.startswith("#/components/schemas/")
        assert ref.rsplit("/", 1)[1] in components, ref


def test_a_key_for_an_unregistered_agent_stops_the_gateway(settings, bank):
    only_vera = AgentRegistry([AgentRegistry.load().get("AGT-001")])

    with pytest.raises(ConfigError, match="AGT-002"):
        create_app(settings, agents=only_vera, bank_client=bank)


def test_a_held_action_is_blocked_while_there_is_no_approval_service(
    make_gateway,
    evaluate,
    refund,
    refund_session,
    bank,
    audit,
    ownership,
    policy,
    risk,
    explainer,
):
    gateway = make_gateway(
        checks=[
            *default_checks(ownership=ownership, policy=policy, risk=risk),
            LargeRefundRule(),
        ]
    )
    body = refund()

    decision = evaluate(body, session=refund_session, client=gateway).json()["decision"]

    assert decision["decision"] == "BLOCK"
    assert decision["reason_codes"] == ["DEPENDENCY_UNAVAILABLE", "REFUND_OVER_LIMIT"]
    assert "approval service is not available" in decision["summary"]
    assert bank.calls == []
    stopped, incident, explained = audit.for_correlation(body["correlation_id"])[-3:]
    assert stopped.event_type == "action_stopped"
    assert incident.event_type == "incident_opened"
    assert incident.payload["kind"] == "control_failure"
    assert explained.event_type == "explanation_generated"
    [asked] = explainer.requests
    assert asked.decision is Decision.BLOCK
    assert asked.summary == decision["summary"]
    assert asked.findings == ["Refunds need a person's approval."]


def test_a_held_action_opens_an_approval_and_does_not_run(
    make_gateway, evaluate, refund, refund_session, bank, audit, ownership, policy, risk
):
    approvals = Approvals()
    gateway = make_gateway(
        checks=[
            *default_checks(ownership=ownership, policy=policy, risk=risk),
            LargeRefundRule(),
        ],
        approvals=approvals,
    )
    body = refund()

    outcome = evaluate(body, session=refund_session, client=gateway).json()

    assert outcome["decision"]["decision"] == "HUMAN_REVIEW"
    assert outcome["decision"]["approval_id"] == "APR-000007"
    assert outcome["decision"]["execution_token"] is None
    assert outcome["execution"] is None
    assert approvals.requests == [
        (body["correlation_id"], (ReasonCode.REFUND_OVER_LIMIT,))
    ]
    assert bank.calls == []
    final, explained = audit.for_correlation(body["correlation_id"])[-2:]
    assert final.event_type == "approval_requested"
    assert final.payload["approval_id"] == "APR-000007"
    assert explained.event_type == "explanation_generated"


@pytest.mark.parametrize("failure", [ConnectionError("down"), "not-an-approval-id"])
def test_a_failing_approval_service_blocks_the_held_action(
    make_gateway,
    evaluate,
    refund,
    refund_session,
    bank,
    ownership,
    policy,
    risk,
    failure,
):
    gateway = make_gateway(
        checks=[
            *default_checks(ownership=ownership, policy=policy, risk=risk),
            LargeRefundRule(),
        ],
        approvals=Approvals(failure),
    )

    decision = evaluate(refund(), session=refund_session, client=gateway).json()[
        "decision"
    ]

    assert decision["decision"] == "BLOCK"
    assert decision["reason_codes"][0] == "DEPENDENCY_UNAVAILABLE"
    assert bank.calls == []


def test_every_evaluated_action_leaves_a_complete_audit_trail(evaluate, action, audit):
    allowed, blocked = action(), action(tool_name="wire_transfer")
    evaluate(allowed)
    evaluate(blocked)

    trail = audit.for_correlation(allowed["correlation_id"])
    assert [e.event_type for e in trail] == [
        "action_received",
        "decision_made",
        "action_executed",
    ]
    received, decided, executed = trail
    assert received.payload["authenticated_agent_id"] == "AGT-001"
    assert received.payload["session"]["customer_id"] == "CUS-000123"
    assert received.payload["request"] == allowed
    assert decided.decision == "ALLOW"
    assert decided.payload["reason_codes"] == ["WITHIN_POLICY"]
    assert [c["check"] for c in decided.payload["checks"]] == [
        "context_binding",
        "agent_status",
        "request_freshness",
        "known_tool",
        "bank_policy",
        "customer_scope",
        "repeated_violations",
        "risk_model",
    ]
    assert decided.model_version == "1.1.0"
    assert decided.payload["risk"]["risk_score"] == 0.0
    assert decided.payload["risk"]["correlation_id"] == allowed["correlation_id"]
    assert executed.payload == {
        "tool_name": "get_transactions",
        "status": "succeeded",
        "http_status": 200,
        "error": None,
    }
    assert all(e.actor == "sentinel-gateway" for e in trail)

    stopped, explained = audit.for_correlation(blocked["correlation_id"])[-2:]
    assert stopped.event_type == "action_stopped"
    assert stopped.decision == "BLOCK"
    assert stopped.payload == {"reason_codes": ["UNKNOWN_TOOL"]}
    assert explained.event_type == "explanation_generated"


def test_no_audit_record_holds_a_token(evaluate, action, audit, session_token):
    token = session_token()
    outcome = evaluate(action(), session=token).json()

    text = " ".join(event.model_dump_json() for event in audit.events)
    assert token not in text
    assert outcome["decision"]["execution_token"] not in text
