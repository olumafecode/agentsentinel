"""Sending traces to the collector (US-09.1, ADR-029).

Imported only when OTEL_EXPORTER_OTLP_ENDPOINT is set. Spans wait in memory and a
background thread sends them in batches, so a slow or stopped collector never delays a
request: when the queue is full, new spans are dropped. A service that is stopped does
not wait either, so the spans of its last few seconds are lost.
"""

from opentelemetry import propagate, trace
from opentelemetry.context import Context
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.propagators.textmap import default_getter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import Span, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.sampling import ALWAYS_ON
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

SEND_TIMEOUT_SECONDS = 3
"""The longest one batch is tried for, repeats included."""
QUERY = "url.query"


def send_traces(service: str, version: str, *, own_traces: bool) -> None:
    """Record every request's trace and send it to OTEL_EXPORTER_OTLP_ENDPOINT."""
    provider = TracerProvider(
        # Every trace is kept, even one whose caller asked for it not to be: the
        # default lets a caller switch its own trace off.
        sampler=ALWAYS_ON,
        resource=Resource.create(
            {
                "service.namespace": "agentsentinel",
                "service.name": service,
                "service.version": version,
            }
        ),
    )
    provider.add_span_processor(HideQueries())
    provider.add_span_processor(
        BatchSpanProcessor(OTLPSpanExporter(timeout=SEND_TIMEOUT_SECONDS))
    )
    trace.set_tracer_provider(provider)
    propagate.set_global_textmap(
        OutgoingOnly() if own_traces else TraceContextTextMapPropagator()
    )


class HideQueries(SpanProcessor):
    """Replaces a request's query string, which FastAPI records. The dashboard's
    holds what staff search for."""

    def on_start(self, span: Span, parent_context: Context | None = None) -> None:
        if QUERY in (span.attributes or {}):
            span.set_attribute(QUERY, "REDACTED")


class OutgoingOnly(TraceContextTextMapPropagator):
    """Passes this service's trace on to the services it calls, and ignores the trace
    a caller says its request belongs to."""

    def extract(self, carrier, context=None, getter=default_getter) -> Context:
        return Context() if context is None else context
