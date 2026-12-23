"""Calls to another service join the trace (US-09.1, ADR-029)."""

import httpx2
import pytest
from opentelemetry.trace import SpanKind, StatusCode

from sentinel_telemetry import span
from sentinel_telemetry.outgoing import TracedTransport, traced_client


def client_to(answer):
    return httpx2.Client(transport=TracedTransport(httpx2.MockTransport(answer)))


def test_a_call_is_a_step_and_carries_the_trace(spans):
    seen = []

    def answer(request):
        seen.append(request.headers.get("traceparent"))
        return httpx2.Response(200)

    with span("work"):
        client_to(answer).get("http://risk-engine:8002/v1/score?customer=CUS-000123")

    call, work = spans()
    assert call.name == "GET risk-engine"
    assert call.kind is SpanKind.CLIENT
    assert call.parent.span_id == work.context.span_id
    assert dict(call.attributes) == {
        "http.request.method": "GET",
        "server.address": "risk-engine",
        "server.port": 8002,
        "url.path": "/v1/score",
        "http.response.status_code": 200,
    }
    (sent,) = seen
    version, trace_id, span_id, flags = sent.split("-")
    assert (version, trace_id, span_id) == (
        "00",
        f"{call.context.trace_id:032x}",
        f"{call.context.span_id:016x}",
    )
    assert int(flags, 16) & 1, "the next service is told that this trace is kept"


def test_a_call_outside_a_trace_is_sent_as_it_is(spans):
    seen = []

    def answer(request):
        seen.append("traceparent" in request.headers)
        return httpx2.Response(200)

    assert client_to(answer).get("http://opa:8181/health").status_code == 200

    assert seen == [False]
    assert spans() == ()


@pytest.mark.parametrize(
    ("status", "failed"), [(200, False), (404, False), (409, False), (503, True)]
)
def test_only_a_failure_of_the_other_service_marks_the_call(spans, status, failed):
    with span("work"):
        client_to(lambda _: httpx2.Response(status)).get("http://demo-bank/")

    call, _ = spans()
    assert (call.status.status_code is StatusCode.ERROR) is failed
    assert call.attributes.get("error.type") == ("503" if failed else None)


def test_a_service_that_cannot_be_reached_marks_the_call_and_still_raises(spans):
    def refuse(request):
        raise httpx2.ConnectError("connection refused", request=request)

    with span("work"), pytest.raises(httpx2.ConnectError):
        client_to(refuse).get("http://demo-bank/")

    call, work = spans()
    assert call.attributes["error.type"] == "ConnectError"
    assert call.status.status_code is StatusCode.ERROR
    assert work.status.status_code is not StatusCode.ERROR


def test_a_traced_client_keeps_the_options_it_is_given():
    with traced_client(
        timeout=httpx2.Timeout(1.5), follow_redirects=False, base_url="http://bank"
    ) as client:
        assert client.timeout == httpx2.Timeout(1.5)
        assert client.follow_redirects is False
        assert str(client.base_url) == "http://bank"
