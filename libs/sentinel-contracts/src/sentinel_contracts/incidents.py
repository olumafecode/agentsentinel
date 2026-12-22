"""Incidents and the containment of agents, as the audit trail records them (US-06b,
US-05, ADR-024).

Incidents live in the audit trail, not in a table of their own. ``incident_opened``
carries an IncidentOpened as its payload, under the correlation ID of the action
that opened it, and ``incident_closed`` carries an IncidentClosed. Both name the
agent, which audit migration 004 indexes. An Incident, the record staff read, is
built from those events. Its ID is ``INC-`` followed by the
six-digit position of its ``incident_opened`` event in the trail, the same number as
that event's ``EVT-`` ID, so gateway replicas never need a shared counter.

An agent is quarantined or released by an ``agent_quarantined`` or ``agent_released``
event, whose payload is an AgentQuarantined or an AgentReleased. The agent's latest
such event is its status. An administrator asks the gateway for either change with a
ContainmentChange and gets a ContainmentResult back (US-05.3).

Incident has the fields of the entity of the same name in data/synthetic/models.py;
tests/test_contracts_match_schema.py fails if the two drift apart.
"""

from enum import StrEnum
from typing import Annotated

from pydantic import AwareDatetime, Field, StringConstraints

from sentinel_contracts.actions import Contract, Summary
from sentinel_contracts.identifiers import AgentId, CorrelationId, IncidentId

MAX_POSITION = 999_999
"""The audit trail's last position, and so the highest incident number."""
MAX_INCIDENT_ACTIONS = 20
"""The most actions one incident lists. A quarantine lists the blocked actions that
led to it, which the bank's setting keeps to a handful."""


class IncidentSeverity(StrEnum):
    """How serious an incident is (IRS-2.2)."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class IncidentStatus(StrEnum):
    OPEN = "open"
    CLOSED = "closed"


class IncidentKind(StrEnum):
    """Which of the bank's incidents this is (IRS-2.1)."""

    QUARANTINE = "quarantine"
    """An agent was quarantined, for repeated violations or by the kill switch."""
    FRAUD_REPORT = "fraud_report"
    """A customer reported a transaction they do not recognize (IRS-3.3)."""
    UNTRUSTED_CONTENT = "untrusted_content"
    """An action was blocked because its details came from untrusted content."""
    OTHER_CUSTOMER = "other_customer"
    """An action tried to reach another customer's data."""
    BULK_EXPORT = "bulk_export"
    """An action tried to export customer records in bulk."""
    ABNORMAL_SEQUENCE = "abnormal_sequence"
    """A sequence of actions broke a velocity limit or scored as high risk."""
    CONTROL_FAILURE = "control_failure"
    """A control could not run, so the action was refused."""


Reason = Annotated[str, StringConstraints(min_length=3, max_length=500)]


class QuarantineCause(StrEnum):
    """Why an agent was quarantined."""

    REPEATED_VIOLATIONS = "repeated_violations"
    """Its actions kept breaking the bank's rules (IRS-3.1, AAP-6.3)."""
    KILL_SWITCH = "kill_switch"
    """An administrator quarantined it (IRS-3.2)."""


class AgentQuarantined(Contract):
    """The payload of an ``agent_quarantined`` event."""

    agent_id: AgentId = Field(description="Agent quarantined")
    cause: QuarantineCause = Field(description="Why it was quarantined")
    reason: Reason = Field(
        description="The decision's summary, or the administrator's words"
    )
    correlation_ids: list[CorrelationId] = Field(
        default_factory=list,
        max_length=MAX_INCIDENT_ACTIONS,
        description="For repeated violations, the blocked actions that led to it, "
        "oldest first",
    )


class AgentReleased(Contract):
    """The payload of an ``agent_released`` event."""

    agent_id: AgentId = Field(description="Agent released")
    reason: Reason = Field(
        description="Why it was released, in the administrator's words"
    )


class ContainmentChange(Contract):
    """An administrator's request to quarantine or release an agent."""

    reason: Reason = Field(description="Why, in the administrator's words")


class ContainmentResult(Contract):
    """What a quarantine or release changed."""

    agent_id: AgentId = Field(description="Agent changed")
    quarantined: bool = Field(description="Whether the agent is quarantined now")
    correlation_id: CorrelationId = Field(
        description="Under which the change is recorded in the audit trail"
    )
    closed_incidents: list[IncidentId] = Field(
        default_factory=list,
        description="Quarantine incidents a release closed, oldest first",
    )


class IncidentOpened(Contract):
    """The payload of an ``incident_opened`` event."""

    agent_id: AgentId = Field(description="Agent involved")
    kind: IncidentKind = Field(description="Which of the bank's incidents it is")
    severity: IncidentSeverity = Field(description="How serious it is (IRS-2.2)")
    summary: Summary = Field(description="One line for the dashboard")
    correlation_ids: list[CorrelationId] = Field(
        min_length=1,
        max_length=MAX_INCIDENT_ACTIONS,
        description="Actions that make up the incident, oldest first",
    )


class IncidentClosed(Contract):
    """The payload of an ``incident_closed`` event."""

    incident_id: IncidentId = Field(description="Incident being closed")
    agent_id: AgentId = Field(description="Agent the incident is about")
    reason: Reason = Field(description="Why it was closed, in the closer's words")


class Incident(Contract):
    """An incident as staff read it, built from its events in the audit trail."""

    incident_id: IncidentId = Field(description="Incident identifier")
    agent_id: AgentId = Field(description="Agent involved")
    correlation_ids: list[CorrelationId] = Field(
        min_length=1, description="Actions that make up the incident"
    )
    severity: IncidentSeverity = Field(description="low, medium, high or critical")
    status: IncidentStatus = Field(description="open or closed")
    summary: str = Field(
        max_length=300, description="One-line description for the dashboard"
    )
    opened_at: AwareDatetime = Field(description="When the incident was opened (UTC)")
    closed_at: AwareDatetime | None = Field(
        default=None, description="When it was closed (UTC)"
    )


def incident_id(position: int) -> str:
    """The ID of the incident whose ``incident_opened`` event is at ``position``."""
    if not 1 <= position <= MAX_POSITION:
        raise ValueError(f"audit positions run from 1 to {MAX_POSITION}: {position}")
    return f"INC-{position:06d}"
