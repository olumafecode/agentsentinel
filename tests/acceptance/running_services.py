"""The services as separate processes, for the tests of traces and metrics (US-09).

They run the way their images run them, each in a process of its own with only
environment settings, and Vera's scenarios run as ``docker compose run --rm vera`` runs
them. The services send what they record to ``Collector``, a stand-in for the
OpenTelemetry collector that docker-compose.observability.yml starts. The gateway has
no database here, so it prints its audit events, which the tests read.

conftest.py starts them once for every test that uses the ``services`` fixture.
"""

import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from socket import socket

import httpx2

MAKER, CHECKER, ADMIN = "USRRAPP001", "USRRAPP002", "USRASA001"
SERVICES = {
    "demo-bank": "demo_bank_api.main:create_app",
    "risk-engine": "risk_engine.main:create_app",
    "rag-service": "rag_service.main:create_app",
    "approval-service": "approval_service.main:create_app",
    "gateway": "sentinel_gateway.main:create_app",
}
DASHBOARD = {"dashboard": "dashboard.main:create_app"}
"""Started only by a test that names it."""
WAIT_SECONDS = 60
CUSTOMER_DETAILS = re.compile(r"CUS-\d|ACC-\d|TXN-\d|ORD-\d")
"""What no span and no metric may hold."""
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


@dataclass(frozen=True)
class Point:
    """The latest value of one series of a metric the collector received."""

    service: str
    metric: str
    """Its OpenTelemetry name, such as ``agentsentinel.decisions``."""
    prometheus: tuple[str, ...]
    """The names Prometheus gives it."""
    facts: dict
    value: float
    """A counter's or a gauge's value, or how many times something was timed."""


@dataclass(frozen=True)
class Line:
    """One log line the collector received."""

    namespace: str
    service: str
    level: str
    message: str
    trace_id: str
    facts: dict


class Collector:
    """Stands in for the OpenTelemetry collector: keeps every span and log line it is
    sent, and the latest value of every metric."""

    def __init__(self):
        from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import (
            ExportLogsServiceRequest,
        )
        from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
            ExportMetricsServiceRequest,
        )
        from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
            ExportTraceServiceRequest,
        )

        self._spans = []
        self._lines = []
        self._points = {}
        self._lock = threading.Lock()
        collector = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                sent = self.rfile.read(int(self.headers["Content-Length"]))
                if self.path == "/v1/traces":
                    collector.keep(ExportTraceServiceRequest.FromString(sent))
                if self.path == "/v1/logs":
                    collector.read(ExportLogsServiceRequest.FromString(sent))
                if self.path == "/v1/metrics":
                    collector.measure(ExportMetricsServiceRequest.FromString(sent))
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

    def read(self, sent):
        with self._lock:
            for group in sent.resource_logs:
                sender = values(group.resource.attributes)
                for scope in group.scope_logs:
                    self._lines += [
                        Line(
                            namespace=sender["service.namespace"],
                            service=sender["service.name"],
                            level=found.severity_text,
                            message=found.body.string_value,
                            trace_id=found.trace_id.hex(),
                            facts=values(found.attributes),
                        )
                        for found in scope.log_records
                    ]

    def measure(self, sent):
        with self._lock:
            for group in sent.resource_metrics:
                service = values(group.resource.attributes)["service.name"]
                for scope in group.scope_metrics:
                    for metric in scope.metrics:
                        for point in points(service, metric):
                            facts = tuple(sorted(point.facts.items()))
                            self._points[service, metric.name, facts] = point

    @property
    def lines(self):
        with self._lock:
            return list(self._lines)

    @property
    def points(self):
        with self._lock:
            return list(self._points.values())

    def total(self, metric, **facts):
        """The metric's values added up, over every series that has these facts."""
        return sum(
            point.value
            for point in self.points
            if point.metric == metric and facts.items() <= point.facts.items()
        )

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


def points(service, metric):
    """An OTLP metric's series, with the names Prometheus gives them."""
    kind = metric.WhichOneof("data")
    data = getattr(metric, kind)
    name = metric.name.replace(".", "_")
    unit = {"s": "_seconds", "By": "_bytes"}.get(metric.unit, "")
    if kind == "histogram":
        names = tuple(f"{name}{unit}_{part}" for part in ("bucket", "count", "sum"))
    else:
        counter = kind == "sum" and data.is_monotonic
        names = (f"{name}{unit}{'_total' if counter else ''}",)
    for point in data.data_points:
        if kind == "histogram":
            value = point.count
        else:
            value = getattr(point, point.WhichOneof("value"))
        yield Point(service, metric.name, names, values(point.attributes), value)


def values(attributes):
    """OTLP attributes as a dictionary."""

    def value(item):
        kind = item.WhichOneof("value")
        if kind == "array_value":
            return [value(entry) for entry in item.array_value.values]
        return getattr(item, kind)

    return {entry.key: value(entry.value) for entry in attributes}


def unattached(spans):
    """The spans whose parent is not among them: only the first, in a whole trace."""
    known = {span.span_id for span in spans}
    return [span for span in spans if span.parent_id not in known]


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
        self.ports = {name: free_port() for name in SERVICES | DASHBOARD}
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
                "DASHBOARD_SESSION_KEY",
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
            "DASHBOARD_SECURE_COOKIES": "false",
            "SCENARIO_ADMIN_ID": ADMIN,
            "SCENARIO_ADMIN_PASSWORD": self.keys["STAFF_PASSWORD_" + ADMIN],
            # OpenTelemetry's settings: where to send, and how soon.
            "OTEL_EXPORTER_OTLP_ENDPOINT": collector_url,
            "OTEL_BSP_SCHEDULE_DELAY": "100",
            "OTEL_BLRP_SCHEDULE_DELAY": "100",
            "OTEL_METRIC_EXPORT_INTERVAL": "200",
        }
        for user in ("AUDIT", "RAG", "APPROVAL", "AUDIT_READER"):
            self.environment.pop(f"{user}_DATABASE_URL", None)
        self.output = output
        self.processes = {}

    def url(self, name):
        return f"http://127.0.0.1:{self.ports[name]}"

    def start(self, *names):
        for name in names:
            self.processes[name] = subprocess.Popen(
                [
                    *(sys.executable, "-m", "uvicorn"),
                    *((SERVICES | DASHBOARD)[name], "--factory"),
                    *("--host", "127.0.0.1", "--port", str(self.ports[name])),
                ],
                env=self.environment,
                stdout=(self.output / f"{name}.txt").open("w", encoding="utf-8"),
                stderr=subprocess.STDOUT,
            )
        for name in names:
            until(lambda name=name: self.ready(name), bool)

    def restart(self, name):
        self.processes[name].terminate()
        self.processes[name].wait(timeout=20)
        self.start(name)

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

    def logged(self, correlation_id=None):
        """The lines the services logged, or those about one action, by service."""
        found = {}
        for name in self.processes:
            written = (self.output / f"{name}.txt").read_text(encoding="utf-8")
            found[name] = [
                line
                # What follows the last newline is a line still being written.
                for text in written.split("\n")[:-1]
                if not text.startswith('{"correlation_id"')
                and (line := json.loads(text))
                and correlation_id in (None, line.get("correlation_id"))
            ]
        return found

    def events_until(self, correlation_id, last):
        return until(
            lambda: self.events(correlation_id),
            lambda found: last in {event["event_type"] for event in found},
        )

    def vera(self, *ids):
        """Run Vera's scenarios as Compose does, and return what she printed."""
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
        return run.stdout

    def scenarios(self, *ids):
        """Run Vera's scenarios; the correlation IDs of the actions she proposed, by
        tool and decision."""
        return {
            (tool, decision): correlation_id
            for tool, decision, correlation_id in PROPOSAL.findall(self.vera(*ids))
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
def running(opa, collector_url, output, *names, **settings):
    """The named services, with these environment settings changed."""
    services = Services(*opa, collector_url, output)
    services.environment.update(settings)
    try:
        services.start(*names)
        yield services
    finally:
        services.stop()
