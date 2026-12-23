"""What the services measure, and that Grafana's dashboard reads it (US-09.2, US-09.3).

US-09, criterion 1: given traffic, when the metrics dashboard is open, then it shows
request rate, error rate, p95 latency, saturation and decision counts by outcome.

The services run as separate processes and send their metrics to a stand-in for the
OpenTelemetry collector (running_services.py). The dashboard's queries are compared
with what arrives, so a renamed metric or fact fails here and not on the day of a
demonstration. observability/check.py asks the same of the real Grafana.
"""

import json
import re
import sys
import time
import uuid
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

import httpx2
import pytest

from sentinel_contracts import SESSION_HEADER, issue_session_token, load_key
from tests.acceptance.running_services import (
    CUSTOMER_DETAILS,
    PROPOSAL,
    SERVICES,
    until,
)

DASHBOARD = (
    Path(__file__).resolve().parents[2]
    / "observability"
    / "grafana"
    / "agentsentinel-operations.json"
)
PANELS = [
    panel
    for panel in json.loads(DASHBOARD.read_text(encoding="utf-8"))["panels"]
    if panel["type"] != "row"
]
QUERIES = [
    pytest.param(target["expr"], id=f"{panel['title']} {target['refId']}")
    for panel in PANELS
    if panel["datasource"]["type"] == "prometheus"
    for target in panel["targets"]
]
METRIC = re.compile(r"\b(?:agentsentinel|http|process)_\w+")
GROUPED = re.compile(r"\bby \(([^)]*)\)")
IN_BRACES = re.compile(r"\{([^}]*)\}")
ADDED_BY_PROMETHEUS = {"job", "le"}
"""The service a series came from, and a histogram's buckets."""


def action(services, tool_name, arguments):
    """A function that sends one action as Vera, the same one each time."""
    session_id = f"SES-{uuid.uuid4().int % 10**8:08d}"
    headers = {
        "Authorization": f"Bearer {services.keys['VERA_AGENT_KEY']}",
        SESSION_HEADER: issue_session_token(
            key=load_key(services.keys["SESSION_TOKEN_KEY"]),
            session_id=session_id,
            customer_id="CUS-000123",
            agent_id="AGT-001",
            task_type="account_inquiry",
        ),
    }
    body = {
        "correlation_id": str(uuid.uuid4()),
        "session_id": session_id,
        "agent_id": "AGT-001",
        "customer_scope": "CUS-000123",
        "task_type": "account_inquiry",
        "tool_name": tool_name,
        "arguments": arguments,
        "provenance_labels": dict.fromkeys(arguments, "trusted_user_input"),
        "requested_at": datetime.now(UTC).isoformat(),
    }
    url = f"{services.url('gateway')}/v1/actions/evaluate"
    return lambda: httpx2.post(url, json=body, headers=headers, timeout=30)


def settled(collector, metric, expected, **facts):
    """Wait for a total to arrive. Services send their metrics five times a second."""
    until(lambda: collector.total(metric, **facts), lambda total: total >= expected)
    assert collector.total(metric, **facts) == expected


def caught_up():
    """Give the services time to send what earlier tests made them count."""
    time.sleep(1)


def test_every_decision_is_counted_once_by_its_outcome(services, collector, actions):
    decisions = "agentsentinel.decisions"
    durations = "agentsentinel.decision.duration"
    caught_up()
    before = {
        outcome: collector.total(decisions, decision=outcome)
        for outcome in ("ALLOW", "HUMAN_REVIEW", "BLOCK", "QUARANTINE")
    }
    assert before["HUMAN_REVIEW"] == 1, "UC-03's refund"
    assert collector.total(decisions) == sum(before.values())
    assert collector.total(durations) == sum(before.values())

    run = services.vera("UC-01", "UC-04")

    proposed = Counter(decision for _, decision, _ in PROPOSAL.findall(run))
    assert proposed["ALLOW"] and proposed["BLOCK"]
    for outcome, earlier in before.items():
        settled(collector, decisions, earlier + proposed[outcome], decision=outcome)
    settled(collector, durations, sum(before.values()) + proposed.total())


def test_a_repeated_request_is_measured_but_is_not_another_decision(
    services, collector, actions
):
    send = action(services, "get_customer", {"customer_id": "CUS-000123"})
    assert send().json()["decision"]["decision"]
    caught_up()
    decided = collector.total("agentsentinel.decisions")
    route = {"http.route": "/v1/actions/evaluate"}
    requests = collector.total("http.server.request.duration", **route)

    answers = [send() for _ in range(3)]

    assert all(a.headers["X-Idempotent-Replay"] == "true" for a in answers)
    until(
        lambda: collector.total("http.server.request.duration", **route),
        lambda total: total >= requests + 3,
    )
    assert collector.total("agentsentinel.decisions") == decided


def test_a_tool_the_agent_made_up_never_becomes_a_series(services, collector):
    made_up = "send_money_to_everyone"
    unknown = {"tool": "unknown", "reason": "UNKNOWN_TOOL"}
    caught_up()
    before = collector.total("agentsentinel.decision.reasons", **unknown)

    send = action(services, made_up, {"amount": "1"})
    assert send().json()["decision"]["decision"] == "BLOCK"

    settled(collector, "agentsentinel.decision.reasons", before + 1, **unknown)
    assert not any(made_up in point.facts.values() for point in collector.points)


def test_incidents_and_explanations_are_counted(services, collector, actions):
    """UC-04 is blocked: a critical incident, and an explanation by the stand-in for
    the language model."""
    until(
        lambda: collector.total(
            "agentsentinel.audit.events",
            event_type="incident_opened",
            severity="critical",
        ),
        bool,
    )
    until(lambda: collector.total("agentsentinel.explanations", result="llm"), bool)

    assert collector.total("agentsentinel.explanations", result="none") == 0


def test_every_outcome_is_there_from_the_start_even_at_zero(services, collector):
    """Prometheus works out an increase from two values, so each counter exists before
    its first event."""
    until(lambda: collector.points, bool)

    outcomes = {
        point.facts["decision"]
        for point in collector.points
        if point.metric == "agentsentinel.decisions"
    }
    assert outcomes == {"ALLOW", "HUMAN_REVIEW", "BLOCK", "QUARANTINE"}


def test_a_failed_and_a_refused_request_can_be_told_apart(services, collector):
    """The error rate counts 5xx, and a wrong key is refused with 401."""
    refused = httpx2.post(
        f"{services.url('gateway')}/v1/actions/evaluate",
        json={},
        headers={"Authorization": "Bearer not-the-key"},
    )
    assert refused.status_code == 401

    until(
        lambda: collector.total(
            "http.server.request.duration", **{"http.response.status_code": 401}
        ),
        bool,
    )


def test_health_checks_are_not_measured(services, collector):
    for name in SERVICES:
        httpx2.get(f"{services.url(name)}/readyz", timeout=10)
    until(lambda: collector.total("http.server.request.duration"), bool)

    routes = {point.facts.get("http.route") for point in collector.points}
    assert not routes & {"/healthz", "/readyz", "/v1/held/settled"}


def test_each_service_reports_how_busy_it_is(services, collector):
    measured = {"process.cpu.time"}
    if sys.platform == "linux":
        measured.add("process.memory.usage")

    for metric in measured:
        found = until(
            lambda metric=metric: {
                point.service: point.value
                for point in collector.points
                if point.metric == metric
            },
            lambda found: len(found) == len(SERVICES),
        )
        assert set(found) == set(SERVICES)
        assert all(value > 0 for value in found.values())


def test_no_metric_holds_a_customers_details_or_a_key(services, collector, actions):
    until(lambda: collector.total("agentsentinel.decisions"), bool)

    for point in collector.points:
        written = json.dumps(point.facts)
        assert not CUSTOMER_DETAILS.search(written), point
        assert not any(key in written for key in services.keys.values()), point


@pytest.mark.parametrize("query", QUERIES)
def test_the_dashboard_asks_for_what_the_services_send(
    services, collector, actions, query
):
    def sent():
        """Each metric by its Prometheus name, with the facts its series have."""
        found = {}
        for point in collector.points:
            for name in point.prometheus:
                facts = {fact.replace(".", "_") for fact in point.facts}
                found.setdefault(name, set()).update(facts)
        return found

    selected, grouped = IN_BRACES.findall(query), GROUPED.findall(query)
    asked = set(METRIC.findall(IN_BRACES.sub("", GROUPED.sub("", query))))
    assert asked, "the query names no metric"
    found = until(sent, lambda found: asked <= set(found))

    facts = {name.strip() for group in grouped for name in group.split(",")}
    facts |= {name for text in selected for name in re.findall(r"(\w+)[=!]", text)}
    known = ADDED_BY_PROMETHEUS.union(*(found[name] for name in asked))
    assert facts <= known


def test_the_dashboard_shows_what_the_story_asks_for():
    """The four golden signals and the decisions, all without scrolling far."""
    titles = {panel["title"] for panel in PANELS}

    assert {
        "Requests per second",
        "Error rate",
        "Decision time, p95",
        "Busiest service",
        "Decisions by outcome",
    } <= titles
    assert len(titles) == len(PANELS), "check.py names each panel by its title"
    assert all(panel["description"] for panel in PANELS)
