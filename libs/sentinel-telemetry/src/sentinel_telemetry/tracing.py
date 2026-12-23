"""Starting a service's telemetry, and adding to a trace (US-09.1, ADR-029).

A trace is one request's path through the services: a span for each piece of work,
with its start, its length and a few facts. FastAPI makes the span of each request a
service receives, ``span`` adds the steps inside it, and ``outgoing.traced_client``
carries the trace to the next service.

Traces, and the metrics in metrics.py, are recorded only where
OTEL_EXPORTER_OTLP_ENDPOINT names the OpenTelemetry collector to send them to. Without
it, as in the public demo, every function here does
nothing and the OpenTelemetry SDK is never imported.

A span holds identifiers and outcomes, never what a customer or a member of staff
wrote: no arguments, no account numbers, no exception messages, no query strings.
"""

import os
import threading
from collections.abc import Collection, Iterator, Sequence
from contextlib import contextmanager

from fastapi.telemetry import TelemetryConfig
from opentelemetry import trace
from opentelemetry.trace import Span, SpanKind, StatusCode

ENDPOINT_SETTING = "OTEL_EXPORTER_OTLP_ENDPOINT"
"""OpenTelemetry's own setting: the collector's address, such as http://lgtm:4318."""
HEALTH_PATHS = frozenset({"/healthz", "/readyz"})
"""Asked every few seconds by Docker, Kubernetes, Render and the dashboard, so they
are neither traced nor measured."""
PREFIX = "agentsentinel."
"""Starts the name of every fact this project adds to a span."""

type Fact = str | bool | int | float | Sequence[str]

_lock = threading.Lock()
_started = False


def start(
    service: str,
    version: str,
    *,
    own_traces: bool = False,
    quiet: Collection[str] = (),
) -> TelemetryConfig:
    """Start sending traces and metrics if a collector is set, and return the
    service's settings for ``FastAPI(telemetry=...)``.

    With ``own_traces`` every request starts a new trace, whatever trace its caller
    says it belongs to. The gateway uses it: its callers are agents, which it does
    not trust to name the trace their action is recorded under. ``quiet`` names more
    paths to leave out, besides the health checks.
    """
    global _started
    with _lock:
        if not _started and os.environ.get(ENDPOINT_SETTING, "").strip():
            # Imported here, so a service that sends nothing does not load the SDK.
            from sentinel_telemetry.export import send

            send(service, version, own_traces=own_traces)
            _started = True
    untraced = HEALTH_PATHS | set(quiet)
    return {
        "tracing": True,
        "metrics": True,
        "logs": False,
        "operation_spans": False,
        "auto_configure": False,
        "exclude": lambda scope: scope.get("path") in untraced,
    }


@contextmanager
def span(
    name: str, *, kind: SpanKind = SpanKind.INTERNAL, **facts: Fact | None
) -> Iterator[Span]:
    """Record a piece of work as a step of the current trace, or as the start of a new
    one when there is none.

    Each fact is stored as ``agentsentinel.<name>``; None is left out. When the work
    raises, the span says which exception it was, not its message, which can hold a
    customer's details.
    """
    # Asked for each time, not kept: a tracer kept from before start() would be bound
    # to whichever provider came first.
    tracer = trace.get_tracer("sentinel_telemetry")
    with tracer.start_as_current_span(
        name, kind=kind, record_exception=False, set_status_on_exception=False
    ) as current:
        note(**facts)
        try:
            yield current
        except Exception as exc:
            current.set_attribute("error.type", type(exc).__name__)
            current.set_status(StatusCode.ERROR)
            raise


def note(**facts: Fact | None) -> None:
    """Add facts to the current span, named as ``span`` names them."""
    current = trace.get_current_span()
    if not current.is_recording():
        return
    for name, value in facts.items():
        if value is not None:
            current.set_attribute(PREFIX + name, value)


def trace_id() -> str | None:
    """The current trace's ID, 32 hexadecimal characters, or None when nothing is
    being traced."""
    current = trace.get_current_span()
    if not current.is_recording():
        return None
    return trace.format_trace_id(current.get_span_context().trace_id)
