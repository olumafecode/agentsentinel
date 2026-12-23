"""Where the gateway sends its audit records (FR-13, NFR-06).

Every evaluated action produces action_received, decision_made and then one of
action_executed, approval_requested or action_stopped. An action that is an incident
then gets incident_opened (incidents.py, ADR-024). A blocked, held or quarantined
action may also get explanation_generated, written later by a worker thread
(explanations.py).

- With AUDIT_DATABASE_URL set, the records go to the hash-linked audit trail in
  PostgreSQL (``sentinel_audit.store.AuditStore``, US-19), written with the gateway's
  own database role, which can add rows but never change or delete them.
- Without it, JsonLinesAuditSink writes each record as one line of JSON to standard
  output. That is for local runs only; nothing is chained. It also keeps the most
  recent records in memory, so the history the risk engine and the velocity limits
  read (history.py) still works.

If either of the first two records cannot be written, the gateway refuses the action
rather than run it unaudited.

A sink may also offer ``ready()`` for the readiness probe and ``close()`` for shutdown.
"""

import sys
import threading
from collections import deque
from typing import Any, Protocol, TextIO

from sentinel_contracts import AuditRecord
from sentinel_contracts.audit import TRACE_ID
from sentinel_gateway.measures import event_written
from sentinel_telemetry import span, trace_id


class AuditUnavailable(Exception):
    """An audit record could not be written."""


class AuditSink(Protocol):
    def record(self, event: AuditRecord) -> None:
        """Store one record, or raise an exception if that is not possible."""
        ...


def record_event(sink: AuditSink, event: AuditRecord) -> None:
    """Write one event to the audit trail, with the ID of the trace it was written in
    when the gateway records traces (ADR-029)."""
    with span(f"audit {event.event_type.value}"):
        found = trace_id()
        if found is not None:
            payload = {**event.payload, TRACE_ID: found}
            event = event.model_copy(update={"payload": payload})
        sink.record(event)
    event_written(event)


class JsonLinesAuditSink:
    """Writes each record as one line of JSON, to standard output unless told otherwise.

    The last ``keep`` records stay readable through ``events``.
    """

    def __init__(self, stream: TextIO | None = None, *, keep: int = 20_000) -> None:
        self._stream = stream
        self._kept: deque[AuditRecord] = deque(maxlen=keep)
        self._lock = threading.Lock()

    def record(self, event: AuditRecord) -> None:
        line = event.model_dump_json()
        with self._lock:
            stream = self._stream or sys.stdout
            stream.write(line + "\n")
            stream.flush()
            self._kept.append(event)

    @property
    def events(self) -> list[AuditRecord]:
        with self._lock:
            return list(self._kept)


class InMemoryAuditSink:
    """Keeps records in a list. Used by tests and local experiments."""

    def __init__(self) -> None:
        self._events: list[AuditRecord] = []
        self._lock = threading.Lock()

    def record(self, event: AuditRecord) -> None:
        with self._lock:
            self._events.append(event)

    @property
    def events(self) -> list[AuditRecord]:
        with self._lock:
            return list(self._events)

    def for_correlation(self, correlation_id: str) -> list[AuditRecord]:
        return [
            event for event in self.events if event.correlation_id == correlation_id
        ]


def sink_ready(sink: Any) -> bool:
    """Ask a sink whether it can write now. A sink without ``ready()`` always can."""
    ready = getattr(sink, "ready", None)
    return bool(ready()) if callable(ready) else True


def close_sink(sink: Any) -> None:
    """Release a sink's connections, if it has any."""
    close = getattr(sink, "close", None)
    if callable(close):
        close()
