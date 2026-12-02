"""The gateway's client for the approval service (US-03.2, ADR-020)."""

import json
import uuid
from datetime import UTC, datetime, timedelta

import httpx2
import pytest

from sentinel_contracts import (
    ApprovalClosure,
    Decision,
    ProtectedActionRequest,
    ReasonCode,
)
from sentinel_gateway.approvals import (
    SERVICE_KEY_HEADER,
    ApprovalClient,
    ApprovalsUnavailable,
)
from sentinel_gateway.checks import CheckRecord, Finding, Stage
from sentinel_gateway.orchestrator import combine

KEY = "service-key-for-gateway-tests-0123456789"
NOW = datetime(2027, 1, 15, 9, 0, tzinfo=UTC)
CORRELATION_ID = str(uuid.UUID(int=7, version=4))
REQUEST = ProtectedActionRequest.model_validate(
    {
        "correlation_id": CORRELATION_ID,
        "session_id": "SES-00000042",
        "agent_id": "AGT-001",
        "customer_scope": "CUS-000123",
        "task_type": "refund_request",
        "tool_name": "issue_refund",
        "arguments": {
            "account_id": "ACC-00000123",
            "amount": "750.00",
            "original_transaction_id": "TXN-0000004567",
            "reason": "Item not delivered",
        },
        "provenance_labels": {"account_id": "system"},
        "requested_at": NOW.isoformat(),
    }
)
ASSESSMENT = {
    "correlation_id": CORRELATION_ID,
    "model_version": "1.1.0",
    "feature_schema_version": "1.1.0",
    "risk_score": 0.4,
    "risk_band": "medium",
    "thresholds": {"review_threshold": 0.25, "block_threshold": 0.87},
    "top_features": ["log_amount"],
    "assessed_at": NOW.isoformat(),
}
APPROVAL = {
    "approval_id": "APR-000007",
    "correlation_id": CORRELATION_ID,
    "requested_by": "AGT-001",
    "customer_id": "CUS-000123",
    "tool_name": "issue_refund",
    "kind": "refund",
    "reason": "Refunds above 200.00 USD need a person's approval.",
    "status": "rejected",
    "maker_id": "USRRAPP001",
    "maker_decision": "decline",
    "maker_comment": "The order was delivered.",
    "made_at": (NOW + timedelta(minutes=1)).isoformat(),
    "created_at": NOW.isoformat(),
    "expires_at": (NOW + timedelta(hours=1)).isoformat(),
}


def verdict(assessment=None):
    details = {} if assessment is None else {"assessment": assessment}
    return combine(
        [
            CheckRecord(
                "bank_policy",
                Stage.HARD_RULE,
                Finding(
                    decision=Decision.HUMAN_REVIEW,
                    reasons=(ReasonCode.REFUND_OVER_LIMIT,),
                    summary="Refunds above 200.00 USD need a person's approval.",
                ),
            ),
            CheckRecord("risk_model", Stage.RISK, Finding(details=details)),
        ]
    )


def client_for(handler):
    return ApprovalClient(
        "http://approval-service:8004/",
        service_key=KEY,
        client=httpx2.Client(transport=httpx2.MockTransport(handler)),
        clock=NOW.timestamp,
    )


def test_a_held_action_goes_with_its_reasons_and_risk_score_and_the_service_key():
    sent = []

    def handler(request):
        sent.append(request)
        ticket = {
            "approval_id": "APR-000007",
            "status": "pending_review",
            "expires_at": "2027-01-15T10:00:00Z",
        }
        return httpx2.Response(201, json=ticket)

    approval_id = client_for(handler).request_approval(REQUEST, verdict(ASSESSMENT))

    assert approval_id == "APR-000007"
    [request] = sent
    assert str(request.url) == "http://approval-service:8004/v1/held"
    assert request.headers[SERVICE_KEY_HEADER] == KEY
    body = json.loads(request.content)
    assert body["request"]["correlation_id"] == CORRELATION_ID
    assert body["reason"] == "Refunds above 200.00 USD need a person's approval."
    assert body["reason_codes"] == ["REFUND_OVER_LIMIT"]
    assert body["risk"]["risk_score"] == 0.4
    assert body["held_at"] == "2027-01-15T09:00:00Z"


def test_a_risk_assessment_that_does_not_read_back_is_left_out():
    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        ticket = {
            "approval_id": "APR-000008",
            "status": "pending_review",
            "expires_at": "2027-01-15T10:00:00Z",
        }
        return httpx2.Response(200, json=ticket)

    broken = {**ASSESSMENT, "risk_band": "unknown"}

    assert (
        client_for(handler).request_approval(REQUEST, verdict(broken)) == "APR-000008"
    )
    assert sent[0]["risk"] is None


def test_settled_requests_are_collected_and_closed():
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path, request.url.query))
        if request.method == "GET":
            settled = [
                {
                    "approval": APPROVAL,
                    "request": REQUEST.model_dump(mode="json"),
                    "reason_codes": ["REFUND_OVER_LIMIT"],
                }
            ]
            return httpx2.Response(200, json=settled)
        closed = {
            **APPROVAL,
            "outcome": "stopped",
            "closed_at": "2027-01-15T09:05:00Z",
        }
        return httpx2.Response(200, json=closed)

    client = client_for(handler)
    [item] = client.settled(10)
    closed = client.close_request(
        "APR-000007",
        ApprovalClosure(
            outcome="stopped",
            reason_codes=["REJECTED_BY_HUMAN"],
            closed_at=NOW + timedelta(minutes=5),
        ),
    )

    assert item.request == REQUEST
    assert closed.outcome.value == "stopped"
    assert seen == [
        ("GET", "/v1/held/settled", b"limit=10"),
        ("POST", "/v1/held/APR-000007/closure", b""),
    ]


@pytest.mark.parametrize(
    "answer",
    [
        httpx2.Response(401, json={"error": {"code": "invalid_service_key"}}),
        httpx2.Response(503, json={"error": {"code": "store_unavailable"}}),
        httpx2.Response(201, json={"approval_id": "not-an-id"}),
        httpx2.Response(201, content=b"not json"),
    ],
)
def test_an_answer_the_gateway_cannot_use_means_the_service_is_unavailable(answer):
    client = client_for(lambda request: answer)

    with pytest.raises(ApprovalsUnavailable):
        client.request_approval(REQUEST, verdict())
    with pytest.raises(ApprovalsUnavailable):
        client.settled()
    with pytest.raises(ApprovalsUnavailable):
        client.close_request(
            "APR-000007",
            ApprovalClosure(
                outcome="stopped", reason_codes=["APPROVAL_EXPIRED"], closed_at=NOW
            ),
        )


@pytest.mark.parametrize(
    "failure",
    [httpx2.ConnectError("refused"), httpx2.ReadTimeout("slow")],
)
def test_a_service_that_cannot_be_reached_is_unavailable(failure):
    def handler(request):
        raise failure

    client = client_for(handler)

    with pytest.raises(ApprovalsUnavailable):
        client.request_approval(REQUEST, verdict())
    assert not client.ready()


def test_readiness_follows_the_services_own():
    assert client_for(lambda request: httpx2.Response(200, json={})).ready()
    assert not client_for(lambda request: httpx2.Response(503, json={})).ready()
