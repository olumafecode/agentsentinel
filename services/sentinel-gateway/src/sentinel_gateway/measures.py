"""What the gateway counts and times (US-09.2, ADR-029).

FastAPI measures every request and ``traced_client`` every call to another service.
These are the measures only the gateway can take. Prometheus shows
``agentsentinel.decisions`` as ``agentsentinel_decisions_total``, and the times as
``..._seconds``. The Grafana dashboard in observability/ reads them.

| Measure | Facts |
|---|---|
| ``agentsentinel.decisions`` | ``decision`` |
| ``agentsentinel.decision.reasons`` | ``decision``, ``reason``, ``tool`` |
| ``agentsentinel.decision.duration`` | none |
| ``agentsentinel.check.duration`` | ``check`` |
| ``agentsentinel.audit.events`` | ``event_type``, and ``severity`` for an incident |
| ``agentsentinel.explanations`` | ``result`` |

Every fact has a short, fixed list of values, so an agent cannot fill Prometheus with
values of its own. No fact is about a customer.
"""

from contextlib import AbstractContextManager
from typing import Any

from sentinel_contracts import (
    AuditEventType,
    AuditRecord,
    Decision,
    ExplanationSource,
    FallbackReason,
    GovernanceDecision,
    IncidentSeverity,
)
from sentinel_telemetry import count, observe, timed

DECISIONS = "agentsentinel.decisions"
"""Decisions by outcome (US-09, criterion 1). A repeat of a request already decided is
not a new decision."""
REASONS = "agentsentinel.decision.reasons"
"""Each reason of each decision, with the tool that was asked for."""
DECISION_DURATION = "agentsentinel.decision.duration"
"""From receiving an action to recording its decision. It leaves out the bank's own
work and the explanation, so it is NFR-02's non-generative decision path."""
CHECK_DURATION = "agentsentinel.check.duration"
EVENTS = "agentsentinel.audit.events"
"""Audit events written. Incidents, quarantines and releases are among them, so it
also counts the security events of NFR-11."""
EXPLANATIONS = "agentsentinel.explanations"
"""Explanations asked for, by result: ``llm``, why the fixed template was used
instead, or ``none`` when the service gave no explanation."""
UNKNOWN_TOOL = "unknown"


def start_counts() -> None:
    """Add 0 to the counters, so each exists from the start. Prometheus works out an
    increase from two values, so it would miss the first event of a counter that
    appeared with it."""
    for decision in Decision:
        count(DECISIONS, 0, decision=decision.value)
    for event_type in AuditEventType:
        if event_type is AuditEventType.INCIDENT_OPENED:
            for severity in IncidentSeverity:
                count(EVENTS, 0, **_event(event_type, severity.value))
        else:
            count(EVENTS, 0, **_event(event_type))
    written = ExplanationSource.LLM.value
    for result in (written, *(reason.value for reason in FallbackReason), "none"):
        count(EXPLANATIONS, 0, result=result)


def decision_made(
    decision: GovernanceDecision, *, tool: str | None, seconds: float
) -> None:
    """Count a recorded decision and how long it took. ``tool`` is a registered tool's
    name, or None for anything else, which is the agent's own words."""
    outcome = decision.decision.value
    observe(DECISION_DURATION, seconds)
    count(DECISIONS, decision=outcome)
    for reason in decision.reason_codes:
        count(REASONS, decision=outcome, reason=reason.value, tool=tool or UNKNOWN_TOOL)


def check_timed(check: str) -> AbstractContextManager[None]:
    """Time the check run inside."""
    return timed(CHECK_DURATION, check=check)


def event_written(event: AuditRecord) -> None:
    count(EVENTS, **_event(event.event_type, event.payload.get("severity")))


def explained(result: str) -> None:
    count(EXPLANATIONS, result=result)


def _event(event_type: AuditEventType, severity: Any = None) -> dict[str, str]:
    facts = {"event_type": event_type.value}
    if event_type is AuditEventType.INCIDENT_OPENED:
        facts["severity"] = str(severity)
    return facts
