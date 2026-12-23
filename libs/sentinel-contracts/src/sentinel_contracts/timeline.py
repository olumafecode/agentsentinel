"""An action's timeline: its audit events told as steps, in order (US-06b, ADR-025).

Every event about one action shares its correlation ID. ``build_timeline`` turns
those events into steps, in the order of their positions in the trail, which is the
order things happened. One event can give several steps, always in the same order:

| Event | Steps |
|---|---|
| ``action_received`` | request, tool call, data origin |
| ``decision_made`` | policy result, risk score (when the action was scored), decision |
| ``approval_requested``, ``approval_decided`` | approval |
| ``action_executed``, ``action_stopped`` | outcome |
| ``explanation_generated`` | explanation |
| ``agent_quarantined``, ``agent_released`` | containment |
| ``incident_opened``, ``incident_closed`` | incident |

Each step keeps its event's ID, time, actor and correlation ID, and the event's hash
and the hash before it, so it can be matched against ``verify-chain``. Where the
gateway records traces, it also keeps the ID of the trace the event was written in
(ADR-029). The dashboard
and the audit commands use this one function, so the screen, the API and the command
line tell the same story.

A payload is read defensively: a detail the event does not hold is left out, so a
malformed request still gets a timeline.
"""

from collections.abc import Iterable, Mapping
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import AwareDatetime, Field, JsonValue

from sentinel_contracts.actions import Contract
from sentinel_contracts.audit import AuditEventType, split_trace_id
from sentinel_contracts.identifiers import CorrelationId, EventId, Sha256
from sentinel_contracts.incidents import incident_id

MAX_STEPS = 200
"""The most steps a timeline holds. An action has a dozen or so."""
RISK_STAGE = "risk"
"""The stage name the gateway records for the risk check (Stage.RISK)."""


class TimelineStage(StrEnum):
    """What a step tells."""

    REQUEST = "request"
    TOOL_CALL = "tool_call"
    DATA_ORIGIN = "data_origin"
    POLICY = "policy"
    RISK = "risk"
    DECISION = "decision"
    APPROVAL = "approval"
    OUTCOME = "outcome"
    EXPLANATION = "explanation"
    CONTAINMENT = "containment"
    INCIDENT = "incident"


class TimelineOutcome(StrEnum):
    """How the action ended, as far as the trail says."""

    EXECUTED = "executed"
    """The gateway sent it to the bank; ``execution_status`` says what the bank did."""
    STOPPED = "stopped"
    HELD = "held"
    """It waits for a person's decision."""


class TimelineStep(Contract):
    sequence: int = Field(ge=1, description="Place in the timeline, from 1")
    stage: TimelineStage = Field(description="What the step tells")
    at: AwareDatetime = Field(description="When the event was written (UTC)")
    actor: str = Field(description="Who or what wrote it: a service or a staff ID")
    correlation_id: CorrelationId = Field(description="The action's correlation ID")
    event_id: EventId = Field(description="The event the step comes from")
    event_type: AuditEventType = Field(description="That event's type")
    details: dict[str, JsonValue] = Field(description="What the step tells, as facts")
    event_hash: Sha256 | None = Field(default=None, description="The event's hash")
    previous_event_hash: Sha256 | None = Field(
        default=None, description="The hash of the event before it in the trail"
    )
    trace_id: str | None = Field(
        default=None, description="The trace the event was written in, if one was kept"
    )


class Timeline(Contract):
    correlation_id: CorrelationId = Field(description="The action")
    agent_id: str | None = Field(default=None, description="The agent that acted")
    customer_id: str | None = Field(default=None, description="The customer served")
    tool_name: str | None = Field(default=None, description="The tool asked for")
    decision: str | None = Field(
        default=None, description="The decision in force at the end of the timeline"
    )
    outcome: TimelineOutcome | None = Field(default=None, description="How it ended")
    execution_status: str | None = Field(
        default=None, description="What the bank did with an executed action"
    )
    started_at: AwareDatetime = Field(description="When the first event was written")
    ended_at: AwareDatetime = Field(description="When the last event was written")
    steps: list[TimelineStep] = Field(min_length=1, max_length=MAX_STEPS)


def build_timeline(correlation_id: str, events: Iterable[Any]) -> Timeline | None:
    """The timeline of one action from its audit events, or None if it has none.

    ``events`` may hold other actions' events too; only this correlation ID's are
    used. Each event needs ``position``, ``event_id``, ``correlation_id``,
    ``event_type``, ``actor``, ``decision``, ``policy_version``, ``model_version``,
    ``payload`` and ``created_at``, and may have ``event_hash`` and
    ``previous_event_hash``.
    """
    mine = sorted(
        (e for e in events if str(e.correlation_id) == correlation_id),
        key=lambda e: e.position,
    )
    if not mine:
        return None
    steps: list[TimelineStep] = []
    summary = _Summary()
    for event in mine:
        kind = AuditEventType(_value(event.event_type))
        payload, trace_id = split_trace_id(_mapping(event.payload))
        for stage, details in _steps(kind, event, payload, summary):
            if len(steps) == MAX_STEPS:
                break
            steps.append(
                TimelineStep(
                    sequence=len(steps) + 1,
                    stage=stage,
                    at=event.created_at,
                    actor=event.actor,
                    correlation_id=correlation_id,
                    event_id=event.event_id,
                    event_type=kind,
                    details=_present(details),
                    event_hash=getattr(event, "event_hash", None),
                    previous_event_hash=getattr(event, "previous_event_hash", None),
                    trace_id=trace_id,
                )
            )
    return Timeline(
        correlation_id=correlation_id,
        agent_id=summary.agent_id,
        customer_id=summary.customer_id,
        tool_name=summary.tool_name,
        decision=summary.decision,
        outcome=summary.outcome,
        execution_status=summary.execution_status,
        started_at=mine[0].created_at,
        ended_at=mine[-1].created_at,
        steps=steps,
    )


class _Summary:
    """What the timeline says about the action as a whole, gathered step by step."""

    def __init__(self) -> None:
        self.agent_id: str | None = None
        self.customer_id: str | None = None
        self.tool_name: str | None = None
        self.decision: str | None = None
        self.outcome: TimelineOutcome | None = None
        self.execution_status: str | None = None

    def agent(self, value: Any) -> None:
        """The first agent named; a later event never changes it."""
        if self.agent_id is None and isinstance(value, str):
            self.agent_id = value


def _steps(
    kind: AuditEventType,
    event: Any,
    payload: Mapping[str, Any],
    summary: _Summary,
) -> list[tuple[TimelineStage, dict[str, Any]]]:
    """The steps one event gives, noting what it says about the whole action."""
    decision = _value(event.decision)
    if kind is AuditEventType.ACTION_RECEIVED:
        request = _mapping(payload.get("request"))
        session = _mapping(payload.get("session"))
        summary.agent(payload.get("authenticated_agent_id"))
        summary.customer_id = _text(session.get("customer_id")) or _text(
            request.get("customer_scope")
        )
        summary.tool_name = _text(request.get("tool_name"))
        return [
            (
                TimelineStage.REQUEST,
                {
                    "agent_id": payload.get("authenticated_agent_id"),
                    "claimed_agent_id": request.get("agent_id"),
                    "customer_id": session.get("customer_id"),
                    "customer_scope": request.get("customer_scope"),
                    "session_id": request.get("session_id"),
                    "task_type": request.get("task_type"),
                    "requested_at": request.get("requested_at"),
                    "session_error": payload.get("session_error"),
                },
            ),
            (
                TimelineStage.TOOL_CALL,
                {
                    "tool_name": request.get("tool_name"),
                    "arguments": request.get("arguments"),
                },
            ),
            (
                TimelineStage.DATA_ORIGIN,
                {"provenance_labels": request.get("provenance_labels")},
            ),
        ]
    if kind is AuditEventType.DECISION_MADE:
        summary.decision = decision
        checks = [_check(entry) for entry in _list(payload.get("checks"))]
        scoring = [check for check in checks if check.get("stage") == RISK_STAGE]
        found = [
            (
                TimelineStage.POLICY,
                {
                    "policy_version": event.policy_version,
                    "checks": [c for c in checks if c.get("stage") != RISK_STAGE],
                    "sensitive_origins": payload.get("sensitive_origins"),
                },
            )
        ]
        if payload.get("risk") is not None or scoring:
            found.append(
                (
                    TimelineStage.RISK,
                    {
                        "model_version": event.model_version,
                        "assessment": payload.get("risk"),
                        "checks": scoring,
                    },
                )
            )
        found.append(
            (
                TimelineStage.DECISION,
                {
                    "decision": decision,
                    "reason_codes": payload.get("reason_codes"),
                    "summary": payload.get("summary"),
                    "approval_id": payload.get("approval_id"),
                },
            )
        )
        return found
    if kind is AuditEventType.APPROVAL_REQUESTED:
        summary.outcome = TimelineOutcome.HELD
        return [(TimelineStage.APPROVAL, {**payload, "held": True})]
    if kind is AuditEventType.APPROVAL_DECIDED:
        summary.decision = decision
        return [(TimelineStage.APPROVAL, {**payload, "decision": decision})]
    if kind is AuditEventType.ACTION_EXECUTED:
        summary.outcome = TimelineOutcome.EXECUTED
        summary.execution_status = _text(payload.get("status"))
        return [(TimelineStage.OUTCOME, {**payload, "outcome": "executed"})]
    if kind is AuditEventType.ACTION_STOPPED:
        summary.outcome = TimelineOutcome.STOPPED
        stopped = {**payload, "outcome": "stopped", "decision": decision}
        return [(TimelineStage.OUTCOME, stopped)]
    if kind is AuditEventType.EXPLANATION_GENERATED:
        return [(TimelineStage.EXPLANATION, dict(payload))]
    if kind in (AuditEventType.AGENT_QUARANTINED, AuditEventType.AGENT_RELEASED):
        summary.agent(payload.get("agent_id"))
        quarantined = kind is AuditEventType.AGENT_QUARANTINED
        change = "quarantined" if quarantined else "released"
        return [(TimelineStage.CONTAINMENT, {**payload, "change": change})]
    if kind is AuditEventType.INCIDENT_OPENED:
        summary.agent(payload.get("agent_id"))
        opened = {
            **payload,
            "change": "opened",
            "incident_id": incident_id(event.position),
        }
        return [(TimelineStage.INCIDENT, opened)]
    if kind is AuditEventType.INCIDENT_CLOSED:
        return [(TimelineStage.INCIDENT, {**payload, "change": "closed"})]
    if kind is AuditEventType.POLICY_EVALUATED:
        return [(TimelineStage.POLICY, dict(payload))]
    if kind is AuditEventType.RISK_ASSESSED:
        return [(TimelineStage.RISK, dict(payload))]
    return []


def _check(entry: Any) -> dict[str, Any]:
    """One check's result. Its details stay, except the risk assessment, which the
    decision records once on its own."""
    found = _mapping(entry)
    details = {
        name: value
        for name, value in _mapping(found.get("details")).items()
        if name != "assessment"
    }
    return {
        "check": found.get("check"),
        "stage": found.get("stage"),
        "decision": found.get("decision"),
        "reason_codes": found.get("reason_codes"),
        "details": details,
    }


def _present(details: Mapping[str, Any]) -> dict[str, Any]:
    """The details without the ones the event does not hold."""
    return {
        name: value.isoformat() if isinstance(value, datetime) else value
        for name, value in details.items()
        if value is not None
    }


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _value(item: Any) -> Any:
    return getattr(item, "value", item)
