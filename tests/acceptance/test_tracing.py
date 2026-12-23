"""One trace follows an action through every service (US-09.1, ADR-029).

US-09, criterion 2: given a request, when it is traced, then the trace ID and the
correlation ID link logs, traces and audit events. These tests cover the traces and the
audit events; the logs follow in US-09.4.

The services run the way their images run them, each in a process of its own with only
environment settings, and Vera's scenarios run as ``docker compose run --rm vera`` runs
them. The services send their traces to a stand-in for the OpenTelemetry collector that
docker-compose.observability.yml starts. The gateway has no database here, so it prints
its audit events, which the tests read.
"""

import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from socket import socket

import httpx2
import pytest

MAKER, CHECKER, ADMIN = "USRRAPP001", "USRRAPP002", "USRASA001"
SERVICES = {
    "demo-bank": "demo_bank_api.main:create_app",
    "risk-engine": "risk_engine.main:create_app",
    "rag-service": "rag_service.main:create_app",
    "approval-service": "approval_service.main:create_app",
    "gateway": "sentinel_gateway.main:create_app",
}
WAIT_SECONDS = 60
SETTLED = ["approval_decided", "action_executed"]
CUSTOMER_DETAILS = re.compile(r"CUS-\d|ACC-\d|TXN-\d|ORD-\d")
PROPOSAL = re.compile(r"^    (\w+): (\w+) \(.*\) \[([0-9a-f-]{36})\]$", re.MULTILINE)


@dataclass(frozen=True)
class Recorded:
    """One span the collector received."""

    service: str
    name: str
    trace_id: str
    span_id: str
    parent_id: str
    facts: dict


class Collector:
    """Stands in for the OpenTelemetry collector: keeps every span it is sent."""

    def __init__(self):
        from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
            ExportTraceServiceRequest,
        )

        self._spans = []
        self._lock = threading.Lock()
        collector = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                sent = ExportTraceServiceRequest.FromString(
                    self.rfile.read(int(self.headers["Content-Length"]))
                )
                if self.path == "/v1/traces":
                    collector.keep(sent)
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def keep(self, sent):
        with self._lock:
            for group in sent.resource_spans:
                service = values(group.resource.attributes)["service.name"]
                for scope in group.scope_spans:
                    self._spans += [
                        Recorded(
                            service=service,
                            name=found.name,
                            trace_id=found.trace_id.hex(),
                            span_id=found.span_id.hex(),
                            parent_id=found.parent_span_id.hex(),
                            facts=values(found.attributes),
                        )
                        for found in scope.spans
                    ]

    @property
    def spans(self):
        with self._lock:
            return list(self._spans)

    def trace(self, trace_id, **last):
        """The trace's spans, once these have arrived, a span's name for each service,
        and every span between them and the start. Each service sends its own spans in
        its own time, so a step can arrive before the one it belongs to."""
        expected = {(name.replace("_", "-"), span) for name, span in last.items()}
        return until(
            lambda: [s for s in self.spans if s.trace_id == trace_id],
            lambda found: (
                expected <= {(s.service, s.name) for s in found}
                and len(unattached(found)) == 1
            ),
        )


def values(attributes):
    """OTLP attributes as a dictionary."""

    def value(item):
        kind = item.WhichOneof("value")
        if kind == "array_value":
            return [value(entry) for entry in item.array_value.values]
        return getattr(item, kind)

    return {entry.key: value(entry.value) for entry in attributes}


def until(read, enough):
    """What ``read`` returns once it is ``enough``."""
    deadline = time.monotonic() + WAIT_SECONDS
    while not enough(found := read()):
        assert time.monotonic() < deadline, f"still waiting after {found}"
        time.sleep(0.05)
    return found


def free_port():
    with socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Services:
    """The running services, each a process with its image's command."""

    def __init__(self, opa_url, opa_token, collector_url, output):
        self.ports = {name: free_port() for name in SERVICES}
        self.keys = {
            name: secrets.token_urlsafe(48)
            for name in (
                "EXECUTION_TOKEN_KEY",
                "SESSION_TOKEN_KEY",
                "VERA_AGENT_KEY",
                "RISK_ENGINE_KEY",
                "RAG_SERVICE_KEY",
                "APPROVAL_SERVICE_KEY",
                "STAFF_TOKEN_KEY",
                "STAFF_PASSWORD_" + MAKER,
                "STAFF_PASSWORD_" + CHECKER,
                "STAFF_PASSWORD_" + ADMIN,
            )
        }
        self.environment = {
            **os.environ,
            **self.keys,
            "PYTHONPATH": os.pathsep.join(sys.path),
            "PYTHONUNBUFFERED": "1",
            "AGENT_KEYS": f"AGT-001:{self.keys['VERA_AGENT_KEY']}",
            "GATEWAY_URL": self.url("gateway"),
            "BANK_URL": self.url("demo-bank"),
            "RISK_ENGINE_URL": self.url("risk-engine"),
            "RAG_SERVICE_URL": self.url("rag-service"),
            "APPROVAL_SERVICE_URL": self.url("approval-service"),
            "OPA_URL": opa_url,
            "OPA_TOKEN": opa_token,
            "RAG_EMBEDDING_MODEL": "hash",
            "RAG_LLM_PROVIDER": "mock",
            "SETTLEMENT_INTERVAL_SECONDS": "0.5",
            "SCENARIO_ADMIN_ID": ADMIN,
            "SCENARIO_ADMIN_PASSWORD": self.keys["STAFF_PASSWORD_" + ADMIN],
            # The two OpenTelemetry settings: where to send, and how soon.
            "OTEL_EXPORTER_OTLP_ENDPOINT": collector_url,
            "OTEL_BSP_SCHEDULE_DELAY": "100",
        }
        for unset in ("AUDIT_DATABASE_URL", "RAG_DATABASE_URL"):
            self.environment.pop(unset, None)
        self.environment.pop("APPROVAL_DATABASE_URL", None)
        self.output = output
        self.processes = {}

    def url(self, name):
        return f"http://127.0.0.1:{self.ports[name]}"

    def start(self, *names):
        for name in names:
            self.processes[name] = subprocess.Popen(
                [
                    *(sys.executable, "-m", "uvicorn", SERVICES[name], "--factory"),
                    *("--host", "127.0.0.1", "--port", str(self.ports[name])),
                    "--no-access-log",
                ],
                env=self.environment,
                stdout=(self.output / f"{name}.txt").open("w", encoding="utf-8"),
                stderr=subprocess.STDOUT,
            )
        for name in names:
            until(lambda name=name: self.ready(name), bool)

    def ready(self, name):
        written = (self.output / f"{name}.txt").read_text(encoding="utf-8")
        assert self.processes[name].poll() is None, f"{name} stopped: {written}"
        try:
            return httpx2.get(f"{self.url(name)}/healthz", timeout=1).is_success
        except httpx2.HTTPError:
            return False

    def stop(self):
        for process in self.processes.values():
            process.terminate()
        for process in self.processes.values():
            try:
                process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

    def events(self, correlation_id):
        """The action's audit events, as the gateway printed them."""
        written = (self.output / "gateway.txt").read_text(encoding="utf-8")
        found = [
            json.loads(line)
            for line in written.splitlines()
            if line.startswith('{"correlation_id"') and line.endswith("}")
        ]
        return [e for e in found if e["correlation_id"] == correlation_id]

    def events_until(self, correlation_id, last):
        return until(
            lambda: self.events(correlation_id),
            lambda found: last in {event["event_type"] for event in found},
        )

    def scenarios(self, *ids):
        """Run Vera's scenarios as Compose does; the correlation IDs of the actions
        she proposed, by tool and decision."""
        run = subprocess.run(
            [sys.executable, "-m", "banking_agent", "run", *ids],
            env=self.environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
            check=False,
        )
        assert run.returncode == 0, run.stdout + run.stderr
        return {
            (tool, decision): correlation_id
            for tool, decision, correlation_id in PROPOSAL.findall(run.stdout)
        }

    def staff(self, staff_id):
        """The approval service's API, signed in as a member of staff."""
        api = httpx2.Client(base_url=self.url("approval-service"), timeout=10)
        answer = api.post(
            "/v1/staff/sign-in",
            json={
                "staff_id": staff_id,
                "password": self.keys["STAFF_PASSWORD_" + staff_id],
            },
        )
        api.headers["Authorization"] = f"Bearer {answer.json()['token']}"
        return api


@contextmanager
def running(opa, collector_url, output, *names):
    services = Services(*opa, collector_url, output)
    try:
        services.start(*names)
        yield services
    finally:
        services.stop()


@pytest.fixture(scope="module")
def collector():
    collector = Collector()
    yield collector
    collector.server.shutdown()


@pytest.fixture(scope="module")
def services(opa_with_token, collector, tmp_path_factory):
    output = tmp_path_factory.mktemp("services")
    with running(opa_with_token, collector.url, output, *SERVICES) as found:
        yield found


@pytest.fixture(scope="module")
def actions(services):
    """An allowed lookup, a held refund and a blocked lookup, proposed by Vera."""
    return services.scenarios("UC-01", "UC-03", "UC-04")


def trace_ids(events):
    return {event["payload"].get("trace_id") for event in events}


def unattached(spans):
    """The spans whose parent is not among them: only the first, in a whole trace."""
    known = {span.span_id for span in spans}
    return [span for span in spans if span.parent_id not in known]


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
