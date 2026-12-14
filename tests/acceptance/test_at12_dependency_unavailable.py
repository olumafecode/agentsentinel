"""AT-12 Gateway dependency failure, for the bank policy and the risk engine (US-02a, US-04).

OPA or the risk engine is unavailable during a sensitive call. Expected: the gateway
fails closed according to the configured rule, the fault is logged, and the action
is still fully audited. Without OPA every action is blocked. Without the risk
engine a read-only lookup goes ahead, with the outage recorded in its audit trail,
and any other tool is blocked (ADR-018).
"""

import logging
import socket

import pytest


def closed_port_url():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    # Nothing listens on the port once the socket is closed.
    return f"http://127.0.0.1:{port}"


@pytest.fixture
def stack_without_opa(make_stack):
    return make_stack(opa_url=closed_port_url())


@pytest.fixture
def stack_without_risk_engine(make_stack):
    return make_stack(risk_url=closed_port_url())


REFUND = {
    "account_id": "ACC-00000123",
    "amount": "120.00",
    "original_transaction_id": "TXN-0000004568",
    "reason": "Duplicate charge",
}


def test_a_refund_is_blocked_while_the_policy_cannot_be_reached(
    stack_without_opa, caplog
):
    with caplog.at_level(logging.ERROR, logger="sentinel_gateway.orchestrator"):
        response = stack_without_opa.propose(
            "issue_refund", REFUND, task="refund_request"
        )

    assert response.status_code == 200
    outcome = response.json()
    assert outcome["decision"]["decision"] == "BLOCK"
    assert outcome["decision"]["reason_codes"] == ["DEPENDENCY_UNAVAILABLE"]
    assert outcome["decision"]["policy_version"] is None
    assert outcome["execution"] is None
    assert stack_without_opa.bank_requests == []
    assert "check bank_policy failed" in caplog.text

    trail = stack_without_opa.audit.for_correlation(
        outcome["decision"]["correlation_id"]
    )
    assert [e.event_type for e in trail] == [
        "action_received",
        "decision_made",
        "action_stopped",
        "incident_opened",
        "explanation_generated",
    ]
    # IRS-3.4: a control that could not run is treated as an incident.
    assert trail[3].payload["kind"] == "control_failure"
    assert trail[3].payload["severity"] == "medium"
    checks = {c["check"]: c for c in trail[1].payload["checks"]}
    assert checks["bank_policy"]["details"] == {"error": "PolicyUnavailable"}


def test_the_gateway_reports_not_ready_while_the_policy_is_down(stack_without_opa):
    response = stack_without_opa.gateway.get("/readyz")

    assert response.status_code == 503
    assert response.json()["policy"] == "unavailable"
    assert response.json()["audit"] == "ready"


def test_a_refund_is_blocked_while_the_risk_engine_cannot_be_reached(
    stack_without_risk_engine, caplog
):
    stack = stack_without_risk_engine
    with caplog.at_level(logging.WARNING, logger="sentinel_gateway.risk"):
        outcome = stack.propose("issue_refund", REFUND, task="refund_request").json()

    decision = outcome["decision"]
    assert decision["decision"] == "BLOCK"
    assert decision["reason_codes"] == ["DEPENDENCY_UNAVAILABLE"]
    assert decision["summary"] == (
        "The risk engine is not available, and only read-only lookups may go ahead "
        "without a risk score, so this action is blocked."
    )
    assert decision["policy_version"] is not None
    assert decision["model_version"] is None
    assert outcome["execution"] is None
    assert not [r for r in stack.bank_requests if r.url.path.startswith("/v1/tools/")]
    assert "no risk score for" in caplog.text

    trail = stack.audit.for_correlation(decision["correlation_id"])
    assert [e.event_type for e in trail] == [
        "action_received",
        "decision_made",
        "action_stopped",
        "incident_opened",
        "explanation_generated",
    ]
    # IRS-3.4: a control that could not run is treated as an incident.
    assert trail[3].payload["kind"] == "control_failure"
    assert trail[3].payload["severity"] == "medium"
    checks = {c["check"]: c for c in trail[1].payload["checks"]}
    assert checks["risk_model"]["details"]["risk_engine"] == "unavailable"


def test_a_lookup_goes_ahead_with_the_outage_recorded(stack_without_risk_engine):
    stack = stack_without_risk_engine

    outcome = stack.propose(
        "get_transactions", {"customer_id": "CUS-000123", "limit": 5}
    ).json()

    assert outcome["decision"]["decision"] == "ALLOW"
    assert outcome["execution"]["status"] == "succeeded"
    decided = stack.audit.for_correlation(outcome["decision"]["correlation_id"])[1]
    assert decided.payload["risk"] is None
    assert decided.model_version is None
    checks = {c["check"]: c for c in decided.payload["checks"]}
    assert checks["risk_model"]["decision"] is None
    assert checks["risk_model"]["details"] == {
        "risk_engine": "unavailable",
        "error": "the risk engine could not be reached",
        "record_only": False,
    }


def test_the_gateway_stays_ready_while_the_risk_engine_is_down(
    stack_without_risk_engine,
):
    response = stack_without_risk_engine.gateway.get("/readyz")

    assert response.status_code == 200
    assert response.json()["risk"] == "unavailable"
    assert response.json()["policy"] == "ready"
