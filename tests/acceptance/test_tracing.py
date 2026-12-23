"""One trace follows an action through every service (US-09.1, ADR-029).

US-09, criterion 2: given a request, when it is traced, then the trace ID and the
correlation ID link logs, traces and audit events. These tests cover the traces and the
audit events; test_logs.py covers the logs.

The services run as separate processes and send their traces to a stand-in for the
OpenTelemetry collector (running_services.py).
"""

import json
import time
import uuid
from datetime import UTC, datetime
from socket import socket

import httpx2
import pytest

from tests.acceptance.running_services import (
    CHECKER,
    CUSTOMER_DETAILS,
    MAKER,
    SERVICES,
    running,
    unattached,
    until,
)

SETTLED = ["approval_decided", "action_executed"]


def trace_ids(events):
    return {event["payload"].get("trace_id") for event in events}


def start_of(spans):
    """The span every other one belongs under."""
    (first,) = unattached(spans)
    assert first.parent_id == ""
    return first


def test_an_allowed_action_is_one_trace_through_every_service_it_reached(
    services, collector, actions
):
    correlation_id = actions["get_transactions", "ALLOW"]
    events = services.events_until(correlation_id, "action_executed")
    (trace_id,) = trace_ids(events)

    spans = collector.trace(
        trace_id,
        gateway="POST /v1/actions/evaluate",
        risk_engine="POST /v1/score",
        demo_bank="POST /v1/tools/{tool_name}",
    )
    first = start_of(spans)

    assert [event["event_type"] for event in events] == [
        "action_received",
        "decision_made",
        "action_executed",
    ]
    assert (first.service, first.name) == ("gateway", "POST /v1/actions/evaluate")
    assert first.facts["agentsentinel.correlation_id"] == correlation_id
    assert first.facts["agentsentinel.agent_id"] == "AGT-001"
    assert first.facts["agentsentinel.tool_name"] == "get_transactions"
    assert first.facts["agentsentinel.decision"] == "ALLOW"
    assert first.facts["agentsentinel.replayed"] is False
    assert first.facts["http.response.status_code"] == 200
    assert {span.service for span in spans} == {"gateway", "risk-engine", "demo-bank"}
    names = {span.name for span in spans}
    assert {
        "check context_binding",
        "check bank_policy",
        "check risk_model",
        "read history",
        "audit action_received",
        "audit decision_made",
        "audit action_executed",
    } <= names


def test_the_risk_engine_works_inside_the_gateways_risk_check(
    services, collector, actions
):
    events = services.events(actions["get_transactions", "ALLOW"])
    (trace_id,) = trace_ids(events)
    spans = {
        span.span_id: span
        for span in collector.trace(
            trace_id,
            gateway="POST /v1/actions/evaluate",
            risk_engine="POST /v1/score",
        )
    }

    (scoring,) = [span for span in spans.values() if span.name == "POST /v1/score"]
    call = spans[scoring.parent_id]
    check = spans[call.parent_id]

    assert scoring.service == "risk-engine"
    assert (call.service, call.facts["url.path"]) == ("gateway", "/v1/score")
    assert check.name == "check risk_model"


def test_a_blocked_action_and_its_explanation_share_a_trace(
    services, collector, actions
):
    (correlation_id,) = [
        found for (_, decision), found in actions.items() if decision == "BLOCK"
    ]
    events = services.events_until(correlation_id, "explanation_generated")
    (trace_id,) = trace_ids(events)

    # The explanation is written after the answer, so its step is the last to end.
    spans = collector.trace(
        trace_id, gateway="explain decision", rag_service="POST /v1/explain"
    )
    first = start_of(spans)

    assert first.facts["agentsentinel.decision"] == "BLOCK"
    objected = [
        span
        for span in spans
        if span.name.startswith("check ")
        and span.facts.get("agentsentinel.decision") == "BLOCK"
    ]
    assert objected, "the check that blocked the action says so"
    assert {span.name for span in spans if span.service == "rag-service"} == {
        "POST /v1/explain",
        "search policy sections",
        "ask language model",
    }


def test_a_held_refund_has_a_second_trace_once_staff_have_decided(
    services, collector, actions
):
    correlation_id = actions["issue_refund", "HUMAN_REVIEW"]
    asked = services.events_until(correlation_id, "approval_requested")
    (approval_id,) = {
        event["payload"]["approval_id"]
        for event in asked
        if event["event_type"] == "approval_requested"
    }
    (held,) = trace_ids(asked)
    comment = "The amount matches the order."
    for staff_id, step, decision in (
        (MAKER, "review", "proceed"),
        (CHECKER, "decision", "approve"),
    ):
        answer = services.staff(staff_id).post(
            f"/v1/approvals/{approval_id}/{step}",
            json={"decision": decision, "comment": comment},
        )
        assert answer.status_code == 200, answer.text

    events = services.events_until(correlation_id, "action_executed")
    settling = [event for event in events if event["event_type"] in SETTLED]
    (settled,) = trace_ids(settling)
    spans = collector.trace(
        settled,
        gateway="settle held action",
        demo_bank="POST /v1/tools/{tool_name}",
        approval_service="POST /v1/held/{approval_id}/closure",
    )
    first = start_of(spans)

    assert [event["event_type"] for event in settling] == SETTLED
    assert settled != held
    assert first.name == "settle held action"
    assert first.facts["agentsentinel.correlation_id"] == correlation_id
    assert first.facts["agentsentinel.approval_id"] == approval_id
    assert first.facts["agentsentinel.outcome"] == "executed"
    held_spans = collector.trace(
        held,
        gateway="POST /v1/actions/evaluate",
        approval_service="POST /v1/held",
    )
    assert start_of(held_spans).facts["agentsentinel.decision"] == "HUMAN_REVIEW"
    # The correlation ID joins the two traces in the logs, which do not hold what staff
    # wrote.
    logged = services.logged(correlation_id)
    for name in ("gateway", "approval-service", "demo-bank"):
        assert {held, settled} <= {line["trace_id"] for line in logged[name]}, name
    assert comment not in json.dumps(services.logged())


def test_an_agent_cannot_choose_or_switch_off_its_trace(services, collector):
    chosen = "0af7651916cd43dd8448eb211c80319c"
    correlation_id = str(uuid.uuid4())
    answer = httpx2.post(
        f"{services.url('gateway')}/v1/actions/evaluate",
        json={
            "correlation_id": correlation_id,
            "session_id": "SES-00000001",
            "agent_id": "AGT-001",
            "customer_scope": "CUS-000123",
            "task_type": "account_inquiry",
            "tool_name": "get_transactions",
            "arguments": {"customer_id": "CUS-000123"},
            "provenance_labels": {"customer_id": "trusted_user_input"},
            "requested_at": datetime.now(UTC).isoformat(),
        },
        headers={
            "Authorization": f"Bearer {services.keys['VERA_AGENT_KEY']}",
            # 00 at the end asks for the trace not to be kept.
            "traceparent": f"00-{chosen}-b7ad6b7169203331-00",
        },
        timeout=30,
    )
    assert answer.json()["decision"]["decision"] == "BLOCK", "it has no session token"

    (trace_id,) = trace_ids(services.events_until(correlation_id, "action_stopped"))
    first = start_of(collector.trace(trace_id, gateway="POST /v1/actions/evaluate"))

    assert trace_id != chosen
    assert first.facts["agentsentinel.correlation_id"] == correlation_id


def test_no_span_holds_a_customers_details_or_a_key(services, collector, actions):
    services.events_until(actions["issue_refund", "HUMAN_REVIEW"], "approval_requested")

    for span in until(lambda: collector.spans, bool):
        written = json.dumps([span.name, span.facts])
        assert not CUSTOMER_DETAILS.search(written), span
        assert not any(key in written for key in services.keys.values()), span


def test_health_checks_and_the_settlement_workers_questions_are_not_traced(
    services, collector, actions
):
    for name in SERVICES:
        httpx2.get(f"{services.url(name)}/readyz", timeout=10)

    paths = {span.facts.get("url.path") for span in collector.spans}

    assert "/v1/score" in paths
    assert not paths & {"/healthz", "/readyz", "/health", "/v1/held/settled"}


@pytest.mark.parametrize("listening", [False, True], ids=["stopped", "silent"])
def test_a_failed_collector_changes_no_decision_and_delays_no_shutdown(
    opa_with_token, tmp_path, listening
):
    """A stopped collector refuses the spans; a silent one takes the connection and
    never answers, so every batch waits for its time limit."""
    with socket() as collector:
        collector.bind(("127.0.0.1", 0))
        if listening:
            collector.listen()
        nobody = f"http://127.0.0.1:{collector.getsockname()[1]}"
        with running(
            opa_with_token, nobody, tmp_path, "demo-bank", "risk-engine", "gateway"
        ) as services:
            # There is no approval service here, so no clean record for Vera either.
            for name in ("SCENARIO_ADMIN_PASSWORD", "SCENARIO_ADMIN_ID"):
                services.environment.pop(name)
            services.environment.pop("APPROVAL_SERVICE_URL")

            started = time.monotonic()
            actions = services.scenarios("UC-01")
            answered = time.monotonic() - started
            started = time.monotonic()
            services.stop()
            stopped = time.monotonic() - started

    assert {decision for _, decision in actions} == {"ALLOW"}
    assert answered < 10
    assert stopped < 10, "docker compose down gives a service 10 seconds"
    assert all(services.logged().values()), "and every line is still JSON"
