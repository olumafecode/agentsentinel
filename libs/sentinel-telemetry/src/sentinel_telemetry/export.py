"""Sending traces and metrics to the collector (US-09.1, US-09.2, ADR-029).

Imported only when OTEL_EXPORTER_OTLP_ENDPOINT is set. Spans wait in memory and a
background thread sends them in batches, so a slow or stopped collector never delays a
request: when the queue is full, new spans are dropped. Another thread sends the
metrics, every minute or as often as OTEL_METRIC_EXPORT_INTERVAL says. A service that
is stopped does not wait either, so its last few seconds are lost.
"""

import socket

from opentelemetry import metrics, propagate, trace
from opentelemetry.context import Context
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.propagators.textmap import default_getter
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import Span, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.sampling import ALWAYS_ON
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from sentinel_telemetry.metrics import watch_process

SEND_TIMEOUT_SECONDS = 3
"""The longest one batch is tried for, repeats included."""
QUERY = "url.query"


def send(service: str, version: str, *, own_traces: bool) -> None:
    """Record every request's trace and the service's metrics, and send both to
    OTEL_EXPORTER_OTLP_ENDPOINT."""
    resource = Resource.create(
        {
            "service.namespace": "agentsentinel",
            "service.name": service,
            "service.version": version,
            # Tells two copies of a service apart: a container's ID.
            "service.instance.id": socket.gethostname(),
        }
    )
    _send_traces(resource, own_traces=own_traces)
    _send_metrics(resource)


def _send_metrics(resource: Resource) -> None:
    reader = PeriodicExportingMetricReader(
        OTLPMetricExporter(timeout=SEND_TIMEOUT_SECONDS)
    )
    provider = MeterProvider(metric_readers=[reader], resource=resource)
    metrics.set_meter_provider(provider)
    watch_process(provider)


def _send_traces(resource: Resource, *, own_traces: bool) -> None:
    # Every trace is kept, even one whose caller asked for it not to be: the default
    # lets a caller switch its own trace off.
    provider = TracerProvider(sampler=ALWAYS_ON, resource=resource)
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
