"""What is sent to the collector, and whose trace a request joins (US-09.1, ADR-029).

tests/acceptance/test_tracing.py starts the real services and reads what they send.
"""

from opentelemetry import propagate
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.trace import get_current_span

from sentinel_telemetry import span
from sentinel_telemetry.export import HideQueries, OutgoingOnly

CALLERS = {"traceparent": "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"}


def test_a_query_string_is_hidden_and_the_path_is_kept():
    provider = TracerProvider(shutdown_on_exit=False)
    provider.add_span_processor(HideQueries())
    tracer = provider.get_tracer("test")

    searched = tracer.start_span(
        "GET", attributes={"url.path": "/timelines", "url.query": "customer=CUS-000123"}
    )
    plain = tracer.start_span("GET", attributes={"url.path": "/overview"})

    assert dict(searched.attributes) == {
        "url.path": "/timelines",
        "url.query": "REDACTED",
    }
    assert dict(plain.attributes) == {"url.path": "/overview"}


def test_the_gateway_ignores_a_callers_trace_and_passes_on_its_own(spans, monkeypatch):
    monkeypatch.setattr(propagate, "_HTTP_TEXT_FORMAT", OutgoingOnly())

    joined = get_current_span(propagate.extract(CALLERS)).get_span_context()
    sent = {}
    with span("decide"):
        propagate.inject(sent)

    (decided,) = spans()
    assert not joined.is_valid
    assert sent["traceparent"].split("-")[1] == f"{decided.context.trace_id:032x}"
