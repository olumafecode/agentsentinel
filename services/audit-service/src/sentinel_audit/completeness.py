"""Audit completeness: does every action have its whole story? (US-19.5, NFR-06)

A complete trail for one correlation ID has, in this order:

1. at least one ``action_received`` (a retry after an audit failure may add a second);
2. exactly one ``decision_made`` with a decision and at least one reason code;
3. exactly one final event that fits the decision: ``action_executed`` for ALLOW,
   ``approval_requested`` for HUMAN_REVIEW, ``action_stopped`` for BLOCK and
   QUARANTINE.

A held action (HUMAN_REVIEW) is complete while it waits for a person. Once the
gateway has settled it (US-03, ADR-021), it also has, after ``approval_requested``,
exactly one ``approval_decided`` with a decision and at least one reason code, then
exactly one event that fits that decision: ``action_executed`` for ALLOW and
``action_stopped`` for BLOCK and QUARANTINE. No other action has either.

Containment and incident events (``agent_quarantined``, ``agent_released``,
``incident_opened``, ``incident_closed``, ADR-024) are not part of an action's story
and are left out of the checks above. Under an action's correlation ID they come
after its final event. A correlation ID that holds only these, as an
administrator's quarantine or release does, is complete as it stands.

The check works on stored events and on the gateway's AuditRecords alike, so the
scenario evaluation in US-26 can reuse it.
"""

from collections.abc import Collection, Iterable
from dataclasses import dataclass
from typing import Any, Protocol

RECEIVED = "action_received"
DECIDED = "decision_made"
APPROVAL_DECIDED = "approval_decided"
HELD = "HUMAN_REVIEW"
CONTAINMENT = frozenset(
    {"agent_quarantined", "agent_released", "incident_opened", "incident_closed"}
)
FINAL_EVENT = {
    "ALLOW": "action_executed",
    "HUMAN_REVIEW": "approval_requested",
    "BLOCK": "action_stopped",
    "QUARANTINE": "action_stopped",
}


class AuditedEvent(Protocol):
    correlation_id: str
    event_type: Any
    decision: Any
    payload: Any


@dataclass(frozen=True)
class IncompleteTrail:
    correlation_id: str
    problems: tuple[str, ...]


@dataclass(frozen=True)
class CompletenessReport:
    actions: int
    incomplete: tuple[IncompleteTrail, ...]

    @property
    def complete(self) -> int:
        return self.actions - len(self.incomplete)

    @property
    def ratio(self) -> float:
        """Share of actions with a complete trail; 1.0 when there are none."""
        return self.complete / self.actions if self.actions else 1.0

    @property
    def ok(self) -> bool:
        return not self.incomplete


def check_completeness(
    events: Iterable[AuditedEvent], *, expected: Collection[str] = ()
) -> CompletenessReport:
    """Check every correlation ID in ``events``, in the order they were written.

    ``expected`` lists correlation IDs that must be present, for example the actions
    a scenario run proposed; one with no events at all is reported as incomplete.
    """
    trails: dict[str, list[AuditedEvent]] = {cid: [] for cid in expected}
    for event in events:
        trails.setdefault(str(event.correlation_id), []).append(event)
    incomplete = []
    for correlation_id, trail in trails.items():
        problems = _problems(trail)
        if problems:
            incomplete.append(IncompleteTrail(correlation_id, tuple(problems)))
    return CompletenessReport(actions=len(trails), incomplete=tuple(incomplete))


def _problems(trail: list[AuditedEvent]) -> list[str]:
    if not trail:
        return ["no audit events at all"]
    every_kind = [_value(event.event_type) for event in trail]
    if all(kind in CONTAINMENT for kind in every_kind):
        return []
    problems = _containment_problems(every_kind)
    trail = [event for event in trail if _value(event.event_type) not in CONTAINMENT]
    kinds = [_value(event.event_type) for event in trail]
    if RECEIVED not in kinds:
        problems.append("action_received is missing")
    decisions = [event for event in trail if _value(event.event_type) == DECIDED]
    if len(decisions) != 1:
        problems.append(f"expected one decision_made, found {len(decisions)}")
        return problems

    decided = decisions[0]
    decision = _value(decided.decision)
    reasons = (decided.payload or {}).get("reason_codes")
    if decision not in FINAL_EVENT:
        problems.append("decision_made has no decision")
        return problems
    if not reasons:
        problems.append("decision_made has no reason codes")
    if RECEIVED in kinds and kinds.index(RECEIVED) > kinds.index(DECIDED):
        problems.append("decision_made comes before action_received")

    final = FINAL_EVENT[decision]
    after = kinds[kinds.index(DECIDED) + 1 :]
    if decision == HELD:
        return problems + _settlement_problems(trail, kinds, after)
    finals = [kind for kind in kinds if kind in FINAL_EVENT.values()]
    if after.count(final) != 1 or len(finals) != 1:
        problems.append(f"expected one {final} after the {decision} decision")
    if APPROVAL_DECIDED in kinds:
        problems.append(f"approval_decided follows a {decision} decision")
    return problems


def _containment_problems(kinds: list[Any]) -> list[str]:
    """Containment and incident events that come before the action's final event."""
    finals = [i for i, kind in enumerate(kinds) if kind in FINAL_EVENT.values()]
    if not finals:
        return []
    return [
        f"{kind} comes before the action's final event"
        for kind in dict.fromkeys(kinds[: finals[0]])
        if kind in CONTAINMENT
    ]


def _settlement_problems(
    trail: list[AuditedEvent], kinds: list[Any], after: list[Any]
) -> list[str]:
    """What is wrong with a held action's events after its decision_made."""
    requested = FINAL_EVENT[HELD]
    if after.count(requested) != 1 or kinds.count(requested) != 1:
        return [f"expected one {requested} after the {HELD} decision"]
    settled = [event for event in trail if _value(event.event_type) == APPROVAL_DECIDED]
    outcomes = [
        kind for kind in kinds if kind in FINAL_EVENT.values() and kind != requested
    ]
    if not settled:
        if outcomes:
            return [f"{outcomes[0]} comes before approval_decided"]
        return []
    if len(settled) != 1:
        return [f"expected one approval_decided, found {len(settled)}"]
    problems = []
    if kinds.index(APPROVAL_DECIDED) < kinds.index(requested):
        problems.append("approval_decided comes before approval_requested")
    resolved = _value(settled[0].decision)
    if resolved not in FINAL_EVENT or resolved == HELD:
        problems.append("approval_decided has no ALLOW, BLOCK or QUARANTINE decision")
        return problems
    if not (settled[0].payload or {}).get("reason_codes"):
        problems.append("approval_decided has no reason codes")
    outcome = FINAL_EVENT[resolved]
    later = kinds[kinds.index(APPROVAL_DECIDED) + 1 :]
    if later.count(outcome) != 1 or len(outcomes) != 1:
        problems.append(f"expected one {outcome} after the approval was decided")
    return problems


def _value(value: Any) -> Any:
    return getattr(value, "value", value)
