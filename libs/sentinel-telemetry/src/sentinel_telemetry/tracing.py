"""Adding to a trace (US-09.1, ADR-029).

A trace is one request's path through the services: a span for each piece of work,
with its start, its length and a few facts. FastAPI makes the span of each request a
service receives, ``span`` adds the steps inside it, and ``outgoing.traced_client``
carries the trace to the next service.

Traces are recorded only where a collector is set (startup.py). Without one, as in the
public demo, every function here does nothing.

A span holds identifiers and outcomes, never what a customer or a member of staff
wrote: no arguments, no account numbers, no exception messages, no query strings.
"""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager

from opentelemetry import trace
from opentelemetry.trace import Span, SpanKind, StatusCode

PREFIX = "agentsentinel."
"""Starts the name of every fact this project adds to a span."""

type Fact = str | bool | int | float | Sequence[str]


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
