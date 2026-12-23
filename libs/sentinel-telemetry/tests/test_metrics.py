"""Counting and timing what a service does (US-09.2, ADR-029)."""

import os
import sys

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from sentinel_telemetry import (
    ENDPOINT_SETTING,
    count,
    metrics,
    observe,
    span,
    start,
    timed,
)
from sentinel_telemetry.outgoing import TracedTransport


def facts(**values):
    return frozenset(values.items())


def test_a_counter_adds_up_for_each_set_of_facts(measured):
    count("agentsentinel.decisions", 0, decision="BLOCK")
    count("agentsentinel.decisions", decision="ALLOW")
    count("agentsentinel.decisions", decision="ALLOW")

    assert measured("agentsentinel.decisions") == {
        facts(decision="ALLOW"): 2,
        facts(decision="BLOCK"): 0,
    }


def test_a_time_is_kept_whether_the_work_succeeds_or_fails(measured):
    observe("agentsentinel.check.duration", 0.2, check="bank_policy")
    with timed("agentsentinel.check.duration", check="bank_policy"):
        pass
    with (
        pytest.raises(ValueError, match="broken"),
        timed("agentsentinel.check.duration", check="risk_model"),
    ):
        raise ValueError("broken")

    assert measured("agentsentinel.check.duration") == {
        facts(check="bank_policy"): 2,
        facts(check="risk_model"): 1,
    }


def test_the_time_a_decision_may_take_is_a_step_of_its_own():
    assert 0.3 in metrics.DURATION_BUCKETS
    assert list(metrics.DURATION_BUCKETS) == sorted(set(metrics.DURATION_BUCKETS))


def test_nothing_is_measured_without_a_collector():
    count("agentsentinel.decisions", decision="ALLOW")
    observe("agentsentinel.decision.duration", 0.1)


def test_requests_are_measured_except_health_checks_and_quiet_paths(
    measured, monkeypatch
):
    monkeypatch.delenv(ENDPOINT_SETTING, raising=False)
    app = FastAPI(telemetry=start("example", "1.0.0", quiet=["/poll"]))

    @app.get("/healthz")
    @app.get("/poll")
    @app.get("/work/{item}")
    def work():
        return {}

    client = TestClient(app)
    for path in ("/healthz", "/poll", "/work/7", "/work/8"):
        client.get(path)

    (series,) = measured("http.server.request.duration").items()
    assert dict(series[0])["http.route"] == "/work/{item}"
    assert series[1] == 2


def test_a_call_to_another_service_is_timed_with_how_it_ended(measured, spans):
    def answer(request):
        if request.url.path == "/down":
            raise httpx2.ConnectError("refused", request=request)
        return httpx2.Response(503 if request.url.path == "/failing" else 200)

    client = httpx2.Client(transport=TracedTransport(httpx2.MockTransport(answer)))
    with span("work"):
        client.get("http://demo-bank/fine")
        client.get("http://demo-bank/failing")
        with pytest.raises(httpx2.ConnectError):
            client.get("http://demo-bank/down")
    client.get("http://demo-bank/fine")  # outside a trace, so it is not timed

    called = {"http.request.method": "GET", "server.address": "demo-bank"}
    assert measured("http.client.request.duration") == {
        facts(**called, **{"http.response.status_code": "200"}): 1,
        facts(**called, **{"http.response.status_code": "503", "error.type": "503"}): 1,
        facts(**called, **{"error.type": "ConnectError"}): 1,
    }


def test_a_process_reports_its_cpu_time_and_memory(measured):
    from opentelemetry.metrics import get_meter_provider

    metrics.watch_process(get_meter_provider())

    (cpu,) = measured("process.cpu.time").values()
    assert 0 < cpu < 10_000
    if sys.platform == "linux":
        (memory,) = measured("process.memory.usage").values()
        assert memory % os.sysconf("SC_PAGE_SIZE") == 0
        assert memory > 10_000_000


def test_memory_is_left_out_where_linux_does_not_say(measured, monkeypatch, tmp_path):
    from opentelemetry.metrics import get_meter_provider

    monkeypatch.setattr(metrics, "MEMORY", tmp_path / "missing")
    metrics.watch_process(get_meter_provider())

    assert measured("process.memory.usage") == {}
    assert measured("process.cpu.time")
