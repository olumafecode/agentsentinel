"""OPA as its image runs it answers only the health check without its token (US-11a.2).

Every service on Render's free tier has a public address, so OPA checks a bearer token,
OPA_TOKEN, on every request but the health check (ADR-009). The rule is
policies/opa/system/authz.rego; ``opa_with_token`` runs OPA with the image's own
arguments, so these tests check the image's configuration as well as the rule.
"""

import json
from pathlib import Path

import httpx2
import pytest

from sentinel_gateway.policy import DECISION_PATH, OpaClient, PolicyUnavailable

ROOT = Path(__file__).resolve().parents[1]
REVISION = json.loads((ROOT / "policies" / "opa" / ".manifest").read_text("utf-8"))[
    "revision"
]
ACTION = {
    "agent": {"agent_id": "AGT-001", "name": "Vera", "allowed_tools": ["get_customer"]},
    "tool": {"tool_name": "get_customer"},
    "action": {
        "task_type": "customer_lookup",
        "tool_name": "get_customer",
        "customer_scope": "CUS-000123",
        "arguments": {"customer_id": "CUS-000123"},
        "provenance_labels": {},
    },
}


@pytest.fixture(scope="module")
def opa(opa_with_token):
    url, token = opa_with_token
    with httpx2.Client(base_url=url, timeout=5) as client:
        yield client, token


def test_the_health_check_needs_no_token(opa):
    client, _ = opa

    assert client.get("/health", params={"bundles": "true"}).status_code == 200


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", DECISION_PATH),
        ("GET", "/v1/data"),
        ("GET", "/v1/policies"),
        ("PUT", "/v1/policies/replaced"),
        ("PUT", "/v1/data/agentsentinel/settings"),
        ("POST", "/v1/query"),
    ],
)
def test_every_other_request_without_the_token_is_refused(opa, method, path):
    client, _ = opa

    response = client.request(method, path, json={})

    assert response.status_code == 401
    assert response.json()["code"] == "unauthorized"


def test_a_wrong_token_is_refused(opa):
    client, token = opa

    response = client.post(
        DECISION_PATH,
        json={"input": ACTION},
        headers={"Authorization": f"Bearer {token}x"},
    )

    assert response.status_code == 401


def test_the_gateway_with_the_token_gets_a_decision_with_the_bundles_revision(
    opa_with_token,
):
    url, token = opa_with_token
    gateway = OpaClient(url, token=token)

    answer = gateway.evaluate(ACTION)

    assert answer.version == REVISION
    assert gateway.ready()


def test_the_gateway_without_the_token_gets_no_decision_but_sees_opa_ready(
    opa_with_token,
):
    url, _ = opa_with_token
    gateway = OpaClient(url)

    with pytest.raises(PolicyUnavailable, match="HTTP 401"):
        gateway.evaluate(ACTION)
    assert gateway.ready()


def test_the_image_turns_the_check_on():
    dockerfile = (ROOT / "policies" / "opa" / "Dockerfile").read_text("utf-8")
    (command,) = [line for line in dockerfile.splitlines() if line.startswith("CMD ")]
    arguments = json.loads(command.removeprefix("CMD "))

    assert "--authentication=token" in arguments
    assert "--authorization=basic" in arguments
