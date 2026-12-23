"""Writing an audit event with the ID of its trace (US-09.1, ADR-029)."""

from datetime import UTC, datetime

import pytest
from opentelemetry.trace import StatusCode

from sentinel_contracts import AuditEventType, AuditRecord
from sentinel_gateway.audit import InMemoryAuditSink, record_event
from sentinel_telemetry import span, trace_id

EVENT = AuditRecord(
    correlation_id="3f2b8c1e-5a7d-4e9b-9c1a-2d4f6a8b0c1e",
    event_type=AuditEventType.ACTION_STOPPED,
    actor="sentinel-gateway",
    payload={"reason_codes": ["CROSS_CUSTOMER"]},
    created_at=datetime(2027, 1, 15, 8, 0, tzinfo=UTC),
)


def test_an_event_is_written_as_it_is_when_nothing_is_traced():
    sink = InMemoryAuditSink()

    record_event(sink, EVENT)

    assert sink.events[0] is EVENT


def test_a_traced_event_carries_the_trace_it_was_written_in(spans):
    sink = InMemoryAuditSink()

    with span("decide"):
        expected = trace_id()
        record_event(sink, EVENT)

    (written,) = sink.events
    assert written.payload == {**EVENT.payload, "trace_id": expected}
    assert written.model_dump(exclude={"payload"}) == EVENT.model_dump(
        exclude={"payload"}
    )
    assert "trace_id" not in EVENT.payload
    assert [step.name for step in spans()] == ["audit action_stopped", "decide"]


def test_a_failed_write_still_reaches_the_gateway_and_marks_its_step(spans):
    class Down:
        def record(self, event):
            raise OSError("the database is down")

    with pytest.raises(OSError, match="the database is down"):
        record_event(Down(), EVENT)

    (step,) = spans()
    assert step.status.status_code is StatusCode.ERROR
    assert step.attributes["error.type"] == "OSError"
