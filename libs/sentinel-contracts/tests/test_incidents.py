"""Incident and containment payloads in the audit trail, and the incident staff read
(US-06b.1, US-05, ADR-024)."""

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from sentinel_contracts import (
    AgentQuarantined,
    AgentReleased,
    AuditEventType,
    ContainmentChange,
    ContainmentResult,
    Incident,
    IncidentClosed,
    IncidentKind,
    IncidentOpened,
    IncidentSeverity,
    IncidentStatus,
    QuarantineCause,
)
from sentinel_contracts.incidents import (
    MAX_INCIDENT_ACTIONS,
    MAX_POSITION,
    incident_id,
)

ACTION = "7a1c9e42-0b3d-4f6a-8e2c-5d7f9b1a3c5e"
OPENED = {
    "agent_id": "AGT-001",
    "kind": "untrusted_content",
    "severity": "high",
    "summary": "issue_refund blocked: its details came from untrusted content",
    "correlation_ids": [ACTION],
}


def test_the_containment_and_incident_events_are_audit_event_types():
    assert {
        AuditEventType.AGENT_QUARANTINED,
        AuditEventType.AGENT_RELEASED,
        AuditEventType.INCIDENT_OPENED,
        AuditEventType.INCIDENT_CLOSED,
    } <= set(AuditEventType)


@pytest.mark.parametrize(
    ("position", "expected"),
    [(1, "INC-000001"), (42, "INC-000042"), (MAX_POSITION, "INC-999999")],
)
def test_an_incident_is_numbered_by_the_position_of_its_event(position, expected):
    assert incident_id(position) == expected


@pytest.mark.parametrize("position", [0, -1, MAX_POSITION + 1])
def test_a_position_outside_the_trail_has_no_incident_number(position):
    with pytest.raises(ValueError, match="audit positions run from 1 to 999999"):
        incident_id(position)


def test_an_opened_incident_round_trips_through_json():
    opened = IncidentOpened.model_validate(OPENED)

    assert opened.kind is IncidentKind.UNTRUSTED_CONTENT
    assert opened.severity is IncidentSeverity.HIGH
    assert opened.model_dump(mode="json") == OPENED


@pytest.mark.parametrize(
    "change",
    [
        pytest.param({"agent_id": "AGENT-1"}, id="agent ID"),
        pytest.param({"kind": "something_else"}, id="kind"),
        pytest.param({"severity": "urgent"}, id="severity"),
        pytest.param({"summary": "no"}, id="summary too short"),
        pytest.param({"summary": "x" * 301}, id="summary too long"),
        pytest.param({"correlation_ids": []}, id="no actions"),
        pytest.param({"correlation_ids": ["not-a-uuid"]}, id="bad correlation ID"),
        pytest.param(
            {"correlation_ids": [ACTION] * (MAX_INCIDENT_ACTIONS + 1)},
            id="too many actions",
        ),
        pytest.param({"note": "extra"}, id="unknown field"),
    ],
)
def test_an_opened_incident_is_checked(change):
    with pytest.raises(ValidationError):
        IncidentOpened.model_validate({**OPENED, **change})


def test_a_closed_incident_names_the_incident_the_agent_and_why():
    closed = IncidentClosed(
        incident_id="INC-000042", agent_id="AGT-001", reason="Released after review"
    )

    assert closed.model_dump(mode="json") == {
        "incident_id": "INC-000042",
        "agent_id": "AGT-001",
        "reason": "Released after review",
    }


@pytest.mark.parametrize(
    "change",
    [
        pytest.param({"incident_id": "INC-42"}, id="incident ID"),
        pytest.param({"reason": "ok"}, id="reason too short"),
        pytest.param({"reason": "x" * 501}, id="reason too long"),
    ],
)
def test_a_closed_incident_is_checked(change):
    fields = {
        "incident_id": "INC-000042",
        "agent_id": "AGT-001",
        "reason": "Released after review",
    }
    with pytest.raises(ValidationError):
        IncidentClosed.model_validate({**fields, **change})


def test_an_incident_as_staff_read_it():
    incident = Incident(
        incident_id="INC-000042",
        agent_id="AGT-001",
        correlation_ids=[ACTION],
        severity=IncidentSeverity.CRITICAL,
        status=IncidentStatus.OPEN,
        summary="Agent AGT-001 quarantined after repeated violations",
        opened_at=datetime(2027, 1, 15, 8, 0, tzinfo=UTC),
    )

    assert incident.closed_at is None
    assert incident.model_dump(mode="json")["status"] == "open"


def test_a_quarantine_for_repeated_violations_lists_the_blocked_actions():
    quarantined = AgentQuarantined(
        agent_id="AGT-001",
        cause=QuarantineCause.REPEATED_VIOLATIONS,
        reason="Vera has had 3 actions blocked within 10 minutes.",
        correlation_ids=[ACTION],
    )

    assert quarantined.model_dump(mode="json") == {
        "agent_id": "AGT-001",
        "cause": "repeated_violations",
        "reason": "Vera has had 3 actions blocked within 10 minutes.",
        "correlation_ids": [ACTION],
    }


def test_the_kill_switch_needs_only_the_agent_and_the_administrator_s_reason():
    quarantined = AgentQuarantined.model_validate(
        {
            "agent_id": "AGT-001",
            "cause": "kill_switch",
            "reason": "Odd refunds",
        }
    )

    assert quarantined.cause is QuarantineCause.KILL_SWITCH
    assert quarantined.correlation_ids == []


@pytest.mark.parametrize(
    "change",
    [
        pytest.param({"agent_id": "AGENT-1"}, id="agent ID"),
        pytest.param({"cause": "bored"}, id="cause"),
        pytest.param({"reason": "no"}, id="reason too short"),
        pytest.param({"reason": "x" * 501}, id="reason too long"),
        pytest.param(
            {"correlation_ids": [ACTION] * (MAX_INCIDENT_ACTIONS + 1)},
            id="too many actions",
        ),
    ],
)
def test_a_quarantine_is_checked(change):
    fields = {"agent_id": "AGT-001", "cause": "kill_switch", "reason": "Odd refunds"}
    with pytest.raises(ValidationError):
        AgentQuarantined.model_validate({**fields, **change})


def test_a_release_names_the_agent_and_why():
    released = AgentReleased(agent_id="AGT-001", reason="Checked and safe")

    assert released.model_dump(mode="json") == {
        "agent_id": "AGT-001",
        "reason": "Checked and safe",
    }
    with pytest.raises(ValidationError):
        AgentReleased(agent_id="AGT-001", reason="ok")


def test_an_administrator_s_change_carries_only_a_reason():
    assert ContainmentChange(reason="Odd refunds").model_dump() == {
        "reason": "Odd refunds"
    }
    for body in ({}, {"reason": "no"}, {"reason": "Odd refunds", "extra": 1}):
        with pytest.raises(ValidationError):
            ContainmentChange.model_validate(body)


def test_the_result_names_the_change_and_the_incidents_it_closed():
    result = ContainmentResult(
        agent_id="AGT-001",
        quarantined=False,
        correlation_id=ACTION,
        closed_incidents=["INC-000042"],
    )

    assert result.model_dump(mode="json") == {
        "agent_id": "AGT-001",
        "quarantined": False,
        "correlation_id": ACTION,
        "closed_incidents": ["INC-000042"],
    }
    with pytest.raises(ValidationError):
        ContainmentResult(
            agent_id="AGT-001",
            quarantined=False,
            correlation_id=ACTION,
            closed_incidents=["INC-42"],
        )
