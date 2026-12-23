"""The kill switch and release (US-05.3, IRS-3.2, IRS-6.1, ADR-024).

An administrator may quarantine any agent at any time, and only an administrator may
release a quarantined one. Both reach the gateway with the administrator's staff
token, which the approval service vouches for (``GET /v1/staff/me``). Only an active
member of staff with the administrator role may go on; the auditor and every other
role are refused, and nothing is written.

Each change is recorded under a new correlation ID, with the administrator's staff
ID as the actor and their reason in the payload:

- Quarantine writes ``agent_quarantined`` and opens a critical quarantine incident.
- Release writes ``agent_released`` and closes every quarantine incident about the
  agent that is still open, the ones its repeated violations opened included.

The agent's status is its latest containment event (containment.py), so every
gateway refuses a quarantined agent's actions from the next one on, and a release
starts its count of blocked actions again. Quarantining an agent that is already
quarantined, or releasing one that is not, changes nothing and is refused. Two
changes to the same agent never run at once, across every gateway that shares the
audit database.
"""

import logging
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime

from pydantic import JsonValue

from sentinel_contracts import (
    AgentQuarantined,
    AgentReleased,
    AuditEventType,
    AuditRecord,
    ContainmentResult,
    IncidentClosed,
    QuarantineCause,
    StaffMember,
    StaffRole,
)
from sentinel_gateway.approvals import (
    ApprovalsUnavailable,
    StaffDirectory,
    StaffUnknown,
)
from sentinel_gateway.audit import AuditSink, AuditUnavailable, record_event
from sentinel_gateway.containment import ContainmentTrail
from sentinel_gateway.incidents import kill_switch_incident
from sentinel_gateway.registry import AgentProfile, AgentRegistry
from sentinel_gateway.settlement import AuditTrail
from sentinel_telemetry import note

log = logging.getLogger("sentinel_gateway.control")


class ControlRefused(Exception):
    """The change was refused, and nothing was written."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


class AgentControl:
    """Quarantines and releases agents for administrators."""

    def __init__(
        self,
        *,
        agents: AgentRegistry,
        containment: ContainmentTrail,
        trail: AuditTrail,
        audit: AuditSink,
        staff: StaffDirectory,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._agents = agents
        self._containment = containment
        self._trail = trail
        self._audit = audit
        self._staff = staff
        self._clock = clock

    def administrator(self, token: str | None) -> StaffMember:
        """The active administrator a staff token belongs to; refused otherwise."""
        if not token:
            raise ControlRefused(
                401, "missing_staff_token", "an administrator's staff token is required"
            )
        try:
            member = self._staff.member(token)
        except StaffUnknown as exc:
            raise ControlRefused(
                401, "invalid_staff_token", "the staff token is not valid"
            ) from exc
        except ApprovalsUnavailable as exc:
            log.warning("could not check a staff token: %s", exc)
            raise ControlRefused(
                503,
                "approvals_unavailable",
                "the approval service could not say who the token belongs to; "
                "try again",
            ) from exc
        if not member.active or StaffRole.ADMINISTRATOR not in member.roles:
            log.warning("%s was refused a change to an agent's status", member.staff_id)
            raise ControlRefused(
                403,
                "not_an_administrator",
                "only an administrator may quarantine or release an agent",
            )
        return member

    def quarantine(
        self, agent_id: str, *, by: StaffMember, reason: str
    ) -> ContainmentResult:
        """Quarantine the agent with the kill switch (IRS-3.2)."""
        agent = self._agent(agent_id)
        with self._trail.exclusive(_lock(agent_id)) as held:
            if not held:
                raise _busy(agent_id)
            if self._containment.state(agent_id).quarantined:
                raise ControlRefused(
                    409, "already_quarantined", f"{agent_id} is already quarantined"
                )
            correlation_id = str(uuid.uuid4())
            note(correlation_id=correlation_id, agent_id=agent_id)
            quarantined = AgentQuarantined(
                agent_id=agent_id, cause=QuarantineCause.KILL_SWITCH, reason=reason
            )
            self._write(
                AuditEventType.AGENT_QUARANTINED,
                correlation_id,
                by,
                quarantined.model_dump(mode="json"),
            )
            incident = kill_switch_incident(
                correlation_id,
                agent_id=agent_id,
                agent_name=agent.name,
                staff_id=by.staff_id,
            )
            try:
                self._write(
                    AuditEventType.INCIDENT_OPENED,
                    correlation_id,
                    by,
                    incident.model_dump(mode="json"),
                )
            except AuditUnavailable:
                # The agent is quarantined already; the gap is logged.
                log.exception("incident record lost for %s", correlation_id)
        log.warning("%s quarantined %s: %s", by.staff_id, agent_id, reason)
        return ContainmentResult(
            agent_id=agent_id, quarantined=True, correlation_id=correlation_id
        )

    def release(
        self, agent_id: str, *, by: StaffMember, reason: str
    ) -> ContainmentResult:
        """Release a quarantined agent and close its quarantine incidents (IRS-6.1)."""
        self._agent(agent_id)
        with self._trail.exclusive(_lock(agent_id)) as held:
            if not held:
                raise _busy(agent_id)
            if not self._containment.state(agent_id).quarantined:
                raise ControlRefused(
                    409, "not_quarantined", f"{agent_id} is not quarantined"
                )
            correlation_id = str(uuid.uuid4())
            note(correlation_id=correlation_id, agent_id=agent_id)
            released = AgentReleased(agent_id=agent_id, reason=reason)
            self._write(
                AuditEventType.AGENT_RELEASED,
                correlation_id,
                by,
                released.model_dump(mode="json"),
            )
            closed = []
            for incident_id in self._containment.open_quarantine_incidents(agent_id):
                closure = IncidentClosed(
                    incident_id=incident_id, agent_id=agent_id, reason=reason
                )
                try:
                    self._write(
                        AuditEventType.INCIDENT_CLOSED,
                        correlation_id,
                        by,
                        closure.model_dump(mode="json"),
                    )
                except AuditUnavailable:
                    # The agent is released already; the incident stays open.
                    log.exception("could not close %s", incident_id)
                    break
                closed.append(incident_id)
        log.warning("%s released %s: %s", by.staff_id, agent_id, reason)
        return ContainmentResult(
            agent_id=agent_id,
            quarantined=False,
            correlation_id=correlation_id,
            closed_incidents=closed,
        )

    def _agent(self, agent_id: str) -> AgentProfile:
        agent = self._agents.get(agent_id)
        if agent is None:
            raise ControlRefused(
                404, "unknown_agent", f"there is no registered agent {agent_id}"
            )
        return agent

    def _write(
        self,
        event_type: AuditEventType,
        correlation_id: str,
        by: StaffMember,
        payload: dict[str, JsonValue],
    ) -> None:
        try:
            record_event(
                self._audit,
                AuditRecord(
                    correlation_id=correlation_id,
                    event_type=event_type,
                    actor=by.staff_id,
                    payload=payload,
                    created_at=datetime.fromtimestamp(self._clock(), tz=UTC),
                ),
            )
        except Exception as exc:
            raise AuditUnavailable(f"could not write {event_type.value}") from exc


def _lock(agent_id: str) -> str:
    return f"agent-containment:{agent_id}"


def _busy(agent_id: str) -> ControlRefused:
    return ControlRefused(
        409,
        "change_in_progress",
        f"another change to {agent_id} is in progress; try again",
    )
