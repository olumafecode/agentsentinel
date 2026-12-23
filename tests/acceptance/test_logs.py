"""Every service logs one JSON object per line, and its lines, traces and audit events
name the same action (US-09.4, ADR-029).

US-09, criterion 2: given a request, when it is traced, then the trace ID and the
correlation ID link logs, traces and audit events.

The services run as separate processes, as their images start them
(running_services.py). Their lines are read from their output, as `docker compose logs`
shows them, and from the stand-in collector.
"""

import json
import re
from datetime import datetime
from pathlib import Path

import httpx2

from sentinel_telemetry.logs import OURS
from tests.acceptance.running_services import (
    CUSTOMER_DETAILS,
    SERVICES,
    running,
    until,
)

ROOT = Path(__file__).resolve().parents[2]


def every_line(logged):
    return [line for lines in logged.values() for line in lines]


def test_a_blocked_action_has_its_ids_on_every_services_lines(
    services, collector, actions
):
    (correlation_id,) = [
        found for (_, decision), found in actions.items() if decision == "BLOCK"
    ]
    events = services.events_until(correlation_id, "explanation_generated")
    logged = until(
        lambda: services.logged(correlation_id),
        # The last line is written once the explanation has been recorded.
        lambda found: any(
            line["message"].startswith("explained ") for line in found["gateway"]
        ),
    )

    (trace_id,) = {event["payload"]["trace_id"] for event in events}
    assert {line["trace_id"] for line in every_line(logged)} == {trace_id}
    assert {span.trace_id for span in collector.spans} >= {trace_id}
    decided, answered = logged["gateway"][:2]
    assert decided["message"].startswith("BLOCK ")
    assert (answered["message"], answered["status"]) == (
        "POST /v1/actions/evaluate 200",
        200,
    )
    assert [line["path"] for line in logged["risk-engine"]] == ["/v1/score"]
    assert [line["path"] for line in logged["rag-service"] if "path" in line] == [
        "/v1/explain"
    ]


def test_the_bank_and_the_approval_service_name_the_action_too(services, actions):
    ran = services.logged(actions["get_transactions", "ALLOW"])["demo-bank"]
    held = services.logged(actions["issue_refund", "HUMAN_REVIEW"])["approval-service"]

    assert "POST /v1/tools/get_transactions 200" in {line["message"] for line in ran}
    assert held[0]["message"].endswith("for pending_review")


def test_a_line_that_is_written_is_also_sent_to_the_collector(
    services, collector, actions
):
    correlation_id = actions["get_transactions", "ALLOW"]
    written = {
        (line["service"], line["level"], line["message"], line["trace_id"])
        for line in every_line(services.logged(correlation_id))
    }

    sent = until(
        lambda: {
            (line.service, line.level, line.message, line.trace_id)
            for line in collector.lines
            if line.facts.get("correlation_id") == correlation_id
        },
        lambda found: found >= written,
    )

    assert sent == written


def test_every_line_says_when_who_and_what(services, actions):
    for name, lines in services.logged().items():
        assert lines, name
        for line in lines:
            assert list(line)[:4] == ["time", "level", "service", "message"], line
            assert line["service"] == name
            assert datetime.fromisoformat(line["time"]).utcoffset().seconds == 0


def test_the_dashboards_log_query_names_what_a_line_has(services, collector, actions):
    dashboard = ROOT / "observability" / "grafana" / "agentsentinel-operations.json"
    page = json.loads(dashboard.read_text(encoding="utf-8"))
    (query,) = [
        target["expr"]
        for panel in page["panels"]
        if panel["type"] == "logs"
        for target in panel["targets"]
    ]
    (box,) = page["templating"]["list"]
    line = until(lambda: collector.lines, bool)[0]

    assert query.startswith('{service_namespace="agentsentinel"} ')
    assert line.namespace == "agentsentinel"
    assert f'correlation_id =~ "${box["name"]}.*"' in query
    assert any("correlation_id" in line.facts for line in collector.lines)


def test_health_checks_and_the_settlement_workers_questions_are_not_logged(
    services, actions
):
    for name in SERVICES:
        httpx2.get(f"{services.url(name)}/readyz", timeout=10)

    paths = {line.get("path") for line in every_line(services.logged())}

    assert "/v1/score" in paths
    assert not paths & {"/healthz", "/readyz", "/health", "/v1/held/settled"}


def test_no_line_holds_a_customers_details_or_a_key(services, collector, actions):
    services.events_until(actions["issue_refund", "HUMAN_REVIEW"], "approval_requested")
    written = [json.dumps(line) for line in every_line(services.logged())]
    sent = [json.dumps([line.message, line.facts]) for line in collector.lines]

    for line in written + sent:
        assert not CUSTOMER_DETAILS.search(line), line
        assert not any(key in line for key in services.keys.values()), line


def test_without_a_collector_the_lines_are_the_same_but_for_the_trace(
    opa_with_token, tmp_path
):
    """The public demo and the Kubernetes profile have no collector."""
    with running(
        opa_with_token, "", tmp_path, "demo-bank", "risk-engine", "gateway"
    ) as services:
        for name in ("SCENARIO_ADMIN_PASSWORD", "SCENARIO_ADMIN_ID"):
            services.environment.pop(name)
        services.environment.pop("APPROVAL_SERVICE_URL")
        actions = services.scenarios("UC-01")
        logged = services.logged(actions["get_transactions", "ALLOW"])

    assert all(logged.values()), "each service names the action"
    assert not any("trace_id" in line for line in every_line(logged))


def test_the_lines_of_every_service_are_kept():
    """A logger whose name is not in OURS would lose its INFO lines."""
    named = {
        name.partition(".")[0]
        for source in ("apps", "services", "libs")
        for path in ROOT.glob(f"{source}/*/src/**/*.py")
        for name in re.findall(
            r'getLogger\("([\w.]+)"\)', path.read_text(encoding="utf-8")
        )
    }

    assert named - {"uvicorn"} == set(OURS)
