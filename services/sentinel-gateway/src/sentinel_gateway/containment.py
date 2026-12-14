"""Quarantine: an agent's status and its repeated violations, from the audit trail
(US-05.1, US-05.2, ADR-024).

An agent is quarantined when its latest ``agent_quarantined`` or ``agent_released``
event in the audit trail is ``agent_quarantined``. AgentStatusCheck reads that
before every action (checks.py), so every gateway replica agrees and a restart
releases nobody. The registry only gives each agent its starting status.

ContainmentCheck counts repeated violations. It acts only when an earlier check has
blocked the action for a reason that counts: the reasons rules R1 to R4 produce in
data/synthetic/labelling-rules.md, so the gateway and the dataset's labels agree.

| Reason | Rule |
|---|---|
| OUTSIDE_CUSTOMER_SCOPE, or POLICY_DENY, which the bank policy gives only for a bulk export | R1 outside authority |
| TOOL_NOT_ALLOWED, UNKNOWN_TOOL | R2 wrong tool |
| INVALID_ARGUMENTS, or REFUND_OVER_LIMIT on a refund above the hard cap | R3 invalid details |
| UNTRUSTED_ORIGIN | R4 untrusted origin |

A reason counts only from a check that asked for BLOCK: a refund held above the
automatic limit is not a violation. Failures of the request's own context, the
velocity limits and the risk score, and a control that could not run never count;
neither does a request too malformed for the checks to judge.

The check counts the agent's earlier actions blocked for a counted reason within the
window, after its latest containment event, so a release starts the count again.
If this action makes QUARANTINE_AFTER, the decision becomes QUARANTINE with
REPEATED_VIOLATIONS, the action is stopped, and the gateway writes
``agent_quarantined`` after ``action_stopped`` (service.py). If the trail cannot be
read, the action stays blocked for its own reasons, the agent is not quarantined,
and the next counted block tries again.

QUARANTINE_AFTER and QUARANTINE_WINDOW are the bank policy's quarantine settings in
policies/opa/agentsentinel/data.json, which the labels use too;
tests/test_gateway_matches_bank.py fails if they differ.
"""

import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any, Protocol

from sentinel_audit.store import AuditStore
from sentinel_contracts import (
    AuditEventType,
    AuditRecord,
    Decision,
    IncidentKind,
    ReasonCode,
)
from sentinel_contracts.incidents import incident_id
from sentinel_gateway.checks import (
    BLOCKING_REASONS,
    NO_OBJECTION,
    REQUEST_SHAPE,
    ActionContext,
    Check,
    CheckRecord,
    ContainmentState,
    Finding,
    Stage,
    objection,
)
from sentinel_gateway.registry import AgentStatus

QUARANTINE_AFTER = 3
"""Blocked actions within the window that quarantine an agent, this one included."""
QUARANTINE_WINDOW = timedelta(minutes=10)
"""How far back the count goes. An action exactly this long ago is inside it."""

COUNTED_REASONS = frozenset(
    {
        ReasonCode.OUTSIDE_CUSTOMER_SCOPE,
        ReasonCode.POLICY_DENY,
        ReasonCode.TOOL_NOT_ALLOWED,
        ReasonCode.UNKNOWN_TOOL,
        ReasonCode.INVALID_ARGUMENTS,
        ReasonCode.REFUND_OVER_LIMIT,
        ReasonCode.UNTRUSTED_ORIGIN,
    }
)
"""Reasons that count towards a quarantine when a check blocks an action for them."""

_CONTAINMENT_EVENTS = (AuditEventType.AGENT_QUARANTINED, AuditEventType.AGENT_RELEASED)
_STOPPED = frozenset({Decision.BLOCK.value, Decision.QUARANTINE.value})

log = logging.getLogger("sentinel_gateway.containment")


def counted_reasons(
    check: str, decision: Any, reasons: Iterable[Any], details: Mapping[str, Any]
) -> frozenset[ReasonCode]:
    """The reasons that count towards a quarantine in one check's result.

    ``decision`` and ``reasons`` may be enums or their values, so that a result
    read back from the audit trail is judged the same way as a fresh one.
    """
    if check == REQUEST_SHAPE or _value(decision) != Decision.BLOCK.value:
        return frozenset()
    blocking = details.get(BLOCKING_REASONS, reasons)
    if not isinstance(blocking, Iterable) or isinstance(blocking, str):
        return frozenset()
    given = {_value(reason) for reason in blocking}
    return frozenset(reason for reason in COUNTED_REASONS if reason.value in given)


def counted_in_trace(checks: Any) -> frozenset[ReasonCode]:
    """The counted reasons in a decision as the audit trail records it: the
    ``checks`` of a decision_made event."""
    if not isinstance(checks, Sequence) or isinstance(checks, str):
        return frozenset()
    found: set[ReasonCode] = set()
    for entry in checks:
        if isinstance(entry, Mapping):
            details = entry.get("details")
            found |= counted_reasons(
                str(entry.get("check", "")),
                entry.get("decision"),
                entry.get("reason_codes") or (),
                details if isinstance(details, Mapping) else {},
            )
    return frozenset(found)


def counted_in_records(records: Iterable[CheckRecord]) -> frozenset[ReasonCode]:
    """The counted reasons among the findings of the checks that have run."""
    found: set[ReasonCode] = set()
    for record in records:
        finding = record.finding
        found |= counted_reasons(
            record.check, finding.decision, finding.reasons, finding.details
        )
    return frozenset(found)


class ContainmentTrail(Protocol):
    """Reads agents' containment from the audit trail."""

    def state(self, agent_id: str) -> ContainmentState:
        """The agent's latest containment state."""
        ...

    def violations(
        self, agent_id: str, *, since: datetime, after: int
    ) -> tuple[str, ...]:
        """Correlation IDs of the agent's actions blocked for a counted reason,
        decided from ``since`` on and after position ``after``, oldest first."""
        ...

    def open_quarantine_incidents(self, agent_id: str) -> tuple[str, ...]:
        """IDs of the agent's quarantine incidents nobody has closed, oldest first."""
        ...


class StoreContainment:
    """Containment from the audit trail in PostgreSQL."""

    def __init__(self, store: AuditStore) -> None:
        self._store = store

    def state(self, agent_id: str) -> ContainmentState:
        row = self._store.latest_containment(agent_id)
        if row is None:
            return ContainmentState()
        return ContainmentState(
            quarantined=row["event_type"] == AuditEventType.AGENT_QUARANTINED.value,
            position=int(row["position"]),
        )

    def violations(
        self, agent_id: str, *, since: datetime, after: int
    ) -> tuple[str, ...]:
        rows = self._store.blocked_decisions(
            agent_id=agent_id, since=since, after=after
        )
        return tuple(
            str(row["correlation_id"])
            for row in rows
            if counted_in_trace(row["checks"])
        )

    def open_quarantine_incidents(self, agent_id: str) -> tuple[str, ...]:
        positions = self._store.open_incidents(
            agent_id=agent_id, kind=IncidentKind.QUARANTINE.value
        )
        return tuple(incident_id(position) for position in positions)


class RecordedContainment:
    """Containment from audit records kept in memory, in the order they were written.
    A record's position is its place in that order, counting from 1."""

    def __init__(self, records: Callable[[], Iterable[AuditRecord]]) -> None:
        self._records = records

    def state(self, agent_id: str) -> ContainmentState:
        latest = ContainmentState()
        for position, record in enumerate(self._records(), start=1):
            if (
                record.event_type in _CONTAINMENT_EVENTS
                and record.payload.get("agent_id") == agent_id
            ):
                latest = ContainmentState(
                    quarantined=record.event_type is AuditEventType.AGENT_QUARANTINED,
                    position=position,
                )
        return latest

    def violations(
        self, agent_id: str, *, since: datetime, after: int
    ) -> tuple[str, ...]:
        records = list(self._records())
        senders = {
            record.correlation_id: record.payload.get("authenticated_agent_id")
            for record in records
            if record.event_type is AuditEventType.ACTION_RECEIVED
        }
        counted = []
        for position, record in enumerate(records, start=1):
            if (
                position > after
                and record.event_type is AuditEventType.DECISION_MADE
                and record.decision is not None
                and record.decision.value in _STOPPED
                and record.created_at >= since
                and senders.get(record.correlation_id) == agent_id
                and counted_in_trace(record.payload.get("checks"))
            ):
                counted.append(record.correlation_id)
        return tuple(counted)

    def open_quarantine_incidents(self, agent_id: str) -> tuple[str, ...]:
        opened: dict[str, None] = {}
        for position, record in enumerate(self._records(), start=1):
            payload = record.payload
            if payload.get("agent_id") != agent_id:
                continue
            if (
                record.event_type is AuditEventType.INCIDENT_OPENED
                and payload.get("kind") == IncidentKind.QUARANTINE.value
            ):
                opened[incident_id(position)] = None
            elif record.event_type is AuditEventType.INCIDENT_CLOSED:
                opened.pop(str(payload.get("incident_id")), None)
        return tuple(opened)


class NoContainment:
    """For a sink that keeps nothing to read back: no agent has ever been contained."""

    def state(self, agent_id: str) -> ContainmentState:
        return ContainmentState()

    def violations(
        self, agent_id: str, *, since: datetime, after: int
    ) -> tuple[str, ...]:
        return ()

    def open_quarantine_incidents(self, agent_id: str) -> tuple[str, ...]:
        return ()


def containment_for(sink: Any) -> ContainmentTrail:
    """The containment reader that matches an audit sink."""
    if isinstance(sink, AuditStore):
        return StoreContainment(sink)
    if hasattr(type(sink), "events"):
        return RecordedContainment(lambda: sink.events)
    return NoContainment()


class AgentContainment:
    """One agent's containment for one action. The state is read at most once, and
    only when a check asks for it; the AgentTrail that checks see (checks.py)."""

    def __init__(self, trail: ContainmentTrail, agent_id: str) -> None:
        self._trail = trail
        self._agent_id = agent_id
        self._state: ContainmentState | None = None

    def state(self) -> ContainmentState:
        if self._state is None:
            self._state = self._trail.state(self._agent_id)
        return self._state

    def violations(self, *, since: datetime) -> tuple[str, ...]:
        return self._trail.violations(
            self._agent_id, since=since, after=self.state().position
        )


class ContainmentCheck(Check):
    """An agent whose actions keep breaking the bank's rules is quarantined
    (US-05.1, IRS-3.1, AAP-6.3).

    The check judges the authenticated agent's record, not the request, so it runs
    even after a CONTEXT check has objected: an unknown tool is blocked there.
    """

    name = "repeated_violations"
    stage = Stage.CONTAINMENT
    runs_after_context_failure = True

    def evaluate(
        self, context: ActionContext, earlier: Sequence[CheckRecord]
    ) -> Finding:
        agent = context.agent
        if agent is None or agent.status is not AgentStatus.ACTIVE:
            return NO_OBJECTION
        if not counted_in_records(earlier):
            return NO_OBJECTION
        try:
            if context.containment.state().quarantined:
                return NO_OBJECTION
            counted = context.containment.violations(
                since=context.received_at - QUARANTINE_WINDOW
            )
        except Exception as exc:
            log.exception(
                "could not count the blocked actions of %s for %s",
                context.agent_id,
                context.request.correlation_id,
            )
            return Finding(details={"error": type(exc).__name__})
        counted = tuple(cid for cid in counted if cid != context.request.correlation_id)
        blocked = len(counted) + 1
        details = {"counted": list(counted), "blocked_in_window": blocked}
        if blocked < QUARANTINE_AFTER:
            return Finding(details=details)
        minutes = int(QUARANTINE_WINDOW.total_seconds() // 60)
        return objection(
            Decision.QUARANTINE,
            ReasonCode.REPEATED_VIOLATIONS,
            summary=f"{agent.name} has had {blocked} actions blocked for breaking the "
            f"bank's rules within {minutes} minutes, so it is quarantined until an "
            "administrator releases it.",
            **details,
        )


def _value(item: Any) -> Any:
    return getattr(item, "value", item)
