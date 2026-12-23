"""What the gateway counts and times (US-09.2, ADR-029).

tests/acceptance/test_metrics.py checks the same with the services running.
"""

from datetime import UTC, datetime

import pytest

from sentinel_contracts import AuditEventType, AuditRecord, Decision
from sentinel_gateway import measures
from sentinel_gateway.audit import InMemoryAuditSink, record_event


def facts(**values):
    return frozenset(values.items())


def event(event_type, **payload):
    return AuditRecord(
        correlation_id="3f2b8c1e-5a7d-4e9b-9c1a-2d4f6a8b0c1e",
        event_type=event_type,
        actor="sentinel-gateway",
        payload=payload,
        created_at=datetime(2027, 1, 15, 8, 0, tzinfo=UTC),
    )


def test_every_counter_starts_at_zero(measured):
    measures.start_counts()

    decisions = measured(measures.DECISIONS)
    assert decisions == {facts(decision=outcome.value): 0 for outcome in Decision}
    events = measured(measures.EVENTS)
    assert set(events.values()) == {0}
    assert {dict(found)["event_type"] for found in events} == {
        kind.value for kind in AuditEventType
    }
    assert facts(event_type="incident_opened", severity="critical") in events
    results = {dict(found)["result"] for found in measured(measures.EXPLANATIONS)}
    assert {"llm", "llm_unavailable", "none"} <= results


def test_an_incident_is_counted_by_its_severity_and_other_events_by_type(measured):
    sink = InMemoryAuditSink()

    record_event(sink, event(AuditEventType.INCIDENT_OPENED, severity="high"))
    record_event(sink, event(AuditEventType.ACTION_STOPPED, severity="ignored"))

    assert measured(measures.EVENTS) == {
        facts(event_type="incident_opened", severity="high"): 1,
        facts(event_type="action_stopped"): 1,
    }


def test_an_event_that_could_not_be_written_is_not_counted(measured):
    class Down:
        def record(self, record):
            raise OSError("the database is down")

    with pytest.raises(OSError, match="the database is down"):
        record_event(Down(), event(AuditEventType.ACTION_RECEIVED))

    assert measured(measures.EVENTS) == {}
