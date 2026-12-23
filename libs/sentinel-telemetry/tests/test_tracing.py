"""Starting and adding to a trace (US-09.1, ADR-029)."""

import os
import subprocess
import sys

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from opentelemetry.trace import StatusCode

from sentinel_telemetry import ENDPOINT_SETTING, note, span, start, trace_id


@pytest.fixture(autouse=True)
def no_collector(monkeypatch):
    monkeypatch.delenv(ENDPOINT_SETTING, raising=False)


def facts(finished):
    return {
        name.removeprefix("agentsentinel."): value
        for name, value in finished.attributes.items()
        if name.startswith("agentsentinel.")
    }


def test_nothing_is_recorded_and_the_sdk_is_not_loaded_without_a_collector():
    script = (
        "import sys\n"
        "from sentinel_telemetry import note, span, start, trace_id\n"
        "start('gateway', '1.0.0', own_traces=True)\n"
        "with span('work', size=1):\n"
        "    note(more=2)\n"
        "    assert trace_id() is None\n"
        "assert not [name for name in sys.modules if name.startswith(\n"
        "    ('opentelemetry.sdk', 'opentelemetry.exporter'))]\n"
    )
    for address in (None, "", "  "):
        environment = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
        if address is not None:
            environment[ENDPOINT_SETTING] = address
        done = subprocess.run(
            [sys.executable, "-c", script],
            env=environment,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert done.returncode == 0, done.stderr


def test_a_step_joins_the_trace_around_it(spans):
    assert trace_id() is None
    with span("outer"):
        found = trace_id()
        with span("inner"):
            assert trace_id() == found
    with span("another"):
        assert trace_id() != found

    inner, outer, another = spans()
    assert [inner.name, outer.name, another.name] == ["inner", "outer", "another"]
    assert inner.parent.span_id == outer.context.span_id
    assert outer.parent is None
    assert f"{outer.context.trace_id:032x}" == found


def test_facts_are_named_for_this_project_and_none_is_left_out(spans):
    note(ignored="there is no step to add this to")
    with span("work", stage="risk", approval_id=None):
        note(decision="BLOCK", reason_codes=["HIGH_RISK"], replayed=False)

    (work,) = spans()
    assert dict(work.attributes) == {
        "agentsentinel.stage": "risk",
        "agentsentinel.decision": "BLOCK",
        "agentsentinel.reason_codes": ("HIGH_RISK",),
        "agentsentinel.replayed": False,
    }


def test_a_failed_step_names_the_exception_and_never_its_message(spans):
    with (
        pytest.raises(ValueError, match="ACC-00000123"),
        span("work"),
    ):
        raise ValueError("ACC-00000123 has no such order")

    (work,) = spans()
    assert work.status.status_code is StatusCode.ERROR
    assert work.attributes["error.type"] == "ValueError"
    assert "ACC-00000123" not in work.to_json()


def test_requests_are_traced_except_health_checks_and_quiet_paths(spans):
    app = FastAPI(telemetry=start("example", "1.0.0", quiet=["/poll"]))

    @app.get("/healthz")
    @app.get("/readyz")
    @app.get("/poll")
    @app.get("/work/{item}")
    def work():
        note(decision="ALLOW")
        return {"trace_id": trace_id()}

    client = TestClient(app)
    for path in ("/healthz", "/readyz", "/poll"):
        assert client.get(path).json() == {"trace_id": None}
    found = client.get("/work/7").json()["trace_id"]

    (request,) = spans()
    assert request.name == "GET /work/{item}"
    assert f"{request.context.trace_id:032x}" == found
    assert facts(request) == {"decision": "ALLOW"}
