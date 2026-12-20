"""US-11a criterion 2: every service but the dashboard and the gateway refuses a call
without its key or token (US-11a.2, ADR-009).

On Render's free tier every service has a public address, so a call between services
must prove who made it. These calls go straight to each service, as anyone on the
internet could send them, without the key or token that the gateway or a member of
staff would send. The health checks and the bank's tool catalogue hold no data and
need none: Render and the dashboard's service health panel use them.

The stack's gateway sends OPA_TOKEN, RISK_ENGINE_KEY and RAG_SERVICE_KEY, and its OPA
runs as the image runs it, so every other acceptance test also shows the keys at work.
"""

import json
from pathlib import Path

import httpx2
import pytest

from sentinel_contracts.ownership import OWNERSHIP_PATH
from sentinel_gateway.policy import DECISION_PATH

CUSTOMER_A = "CUS-000123"
REVISION = json.loads(
    (Path(__file__).resolve().parents[2] / "policies" / "opa" / ".manifest").read_text(
        "utf-8"
    )
)["revision"]


@pytest.fixture(scope="module")
def opa(opa_with_token):
    url, _ = opa_with_token
    with httpx2.Client(base_url=url, timeout=5) as client:
        yield client


def test_opa_refuses_a_decision_without_its_token(opa):
    response = opa.post(DECISION_PATH, json={"input": {}})

    assert response.status_code == 401


@pytest.mark.parametrize(
    ("method", "path", "code"),
    [
        ("POST", "/v1/score", "missing_service_key"),
        ("GET", "/v1/model", "missing_service_key"),
    ],
)
def test_the_risk_engine_refuses_a_call_without_its_key(
    risk_engine, method, path, code
):
    response = risk_engine.request(method, path, json={})

    assert response.status_code == 401
    assert response.json()["error"]["code"] == code


def test_the_explanation_service_refuses_a_call_without_its_key(rag_service):
    response = rag_service.post("/v1/explain", json={})

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "missing_service_key"


@pytest.mark.parametrize(
    ("method", "path", "code"),
    [
        ("POST", "/v1/held", "missing_service_key"),
        ("GET", "/v1/held/settled", "missing_service_key"),
        ("GET", "/v1/approvals", None),
        ("GET", "/v1/staff", None),
    ],
)
def test_the_approval_service_refuses_a_call_without_its_key_or_a_staff_token(
    stack, method, path, code
):
    response = stack.approvals.request(method, path, json={})

    assert response.status_code == 401
    if code:
        assert response.json()["error"]["code"] == code


@pytest.mark.parametrize(
    "path", ["/v1/tools/get_customer", "/v1/tools/issue_refund", OWNERSHIP_PATH]
)
def test_the_bank_refuses_a_call_without_a_gateway_token(stack, path):
    response = stack.bank.post(path, json={"customer_id": CUSTOMER_A})

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "missing_token"


def test_the_health_checks_need_no_key(opa, risk_engine, rag_service, stack):
    assert opa.get("/health", params={"bundles": "true"}).status_code == 200
    for service in (risk_engine, rag_service, stack.approvals, stack.bank):
        assert service.get("/healthz").status_code == 200
        assert service.get("/readyz").status_code == 200


def test_with_its_keys_the_gateway_reaches_opa_and_the_risk_engine(stack):
    outcome = stack.propose("get_customer", {"customer_id": CUSTOMER_A}).json()

    decision = outcome["decision"]
    assert decision["decision"] == "ALLOW"
    assert decision["policy_version"] == REVISION
    assert decision["model_version"] is not None
    trail = stack.audit.for_correlation(decision["correlation_id"])
    assert [event.event_type for event in trail][-1] == "action_executed"
