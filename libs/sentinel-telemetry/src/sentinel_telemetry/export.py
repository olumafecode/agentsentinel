"""Sending traces, metrics and logs to the collector (US-09, ADR-029).

Imported only when OTEL_EXPORTER_OTLP_ENDPOINT is set. Spans and log lines wait in
memory and background threads send them in batches, so a slow or stopped collector never
delays a request: when a queue is full, new ones are dropped. Another thread sends the
metrics, every minute or as often as OTEL_METRIC_EXPORT_INTERVAL says. A service that
is stopped does not wait either, so its last few seconds are lost.
"""

import logging
import socket

from opentelemetry import metrics, propagate, trace
from opentelemetry.context import Context
from opentelemetry.exporter.otlp.proto.http.log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.logs import Logger, LogRecord, SeverityNumber
from opentelemetry.propagators.textmap import default_getter
from opentelemetry.sdk.logs import LoggerProvider
from opentelemetry.sdk.logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import Span, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.sampling import ALWAYS_ON
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from sentinel_telemetry.logs import facts, message
from sentinel_telemetry.metrics import watch_process

SEND_TIMEOUT_SECONDS = 3
"""The longest one batch is tried for, repeats included."""
QUERY = "url.query"


def send(service: str, version: str, *, own_traces: bool) -> None:
    """Record every request's trace and the service's metrics, and send both to
    OTEL_EXPORTER_OTLP_ENDPOINT, with a copy of every line the service logs."""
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
    _send_logs(resource)


def _send_metrics(resource: Resource) -> None:
    reader = PeriodicExportingMetricReader(
        OTLPMetricExporter(timeout=SEND_TIMEOUT_SECONDS)
    )
    provider = MeterProvider(metric_readers=[reader], resource=resource)
    metrics.set_meter_provider(provider)
    watch_process(provider)


def _send_logs(resource: Resource) -> None:
    provider = LoggerProvider(resource=resource)
    provider.add_log_record_processor(
        BatchLogRecordProcessor(OTLPLogExporter(timeout=SEND_TIMEOUT_SECONDS))
    )
    root = logging.getLogger()
    handler = ToCollector(provider.get_logger("sentinel_telemetry"))
    # The lines that are written are the lines that are sent.
    for written in root.handlers:
        for each in written.filters:
            handler.addFilter(each)
    root.addHandler(handler)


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


class ToCollector(logging.Handler):
    """Sends each log line to the collector, with the trace it was written in."""

    SENDERS = ("opentelemetry", "urllib3")
    """What sends the lines. Its own complaints are written but not sent: a collector
    that is down would make a new one of every line it did not take."""
    SEVERITIES = (
        (logging.CRITICAL, SeverityNumber.FATAL),
        (logging.ERROR, SeverityNumber.ERROR),
        (logging.WARNING, SeverityNumber.WARN),
        (logging.INFO, SeverityNumber.INFO),
    )

    def __init__(self, logger: Logger) -> None:
        super().__init__()
        self._logger = logger

    def emit(self, record: logging.LogRecord) -> None:
        if record.name.partition(".")[0] in self.SENDERS:
            return
        try:
            self._logger.emit(
                LogRecord(
                    timestamp=int(record.created * 1e9),
                    severity_text=record.levelname,
                    severity_number=next(
                        (
                            severity
                            for level, severity in self.SEVERITIES
                            if record.levelno >= level
                        ),
                        SeverityNumber.DEBUG,
                    ),
                    body=message(record),
                    attributes=facts(record),
                )
            )
        except Exception:  # noqa: BLE001
            # What logging does with a line it cannot write, so logging never raises.
            self.handleError(record)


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
