"""When a decided action opens an incident, and how serious it is (US-06b, ADR-024).

The Incident Response Standard lists what counts as an incident (IRS-2.1) and how
serious each one is (IRS-2.2). ``incident_for`` applies those rules to one decided
action:

| What happened                                                  | Severity |
|----------------------------------------------------------------|----------|
| The agent was quarantined                                      | critical |
| ``freeze_account`` ran: a customer reported a transaction they | critical |
| do not recognize (IRS-3.3)                                     |          |
| Blocked for UNTRUSTED_ORIGIN                                   | high     |
| Blocked for OUTSIDE_CUSTOMER_SCOPE                             | high     |
| A bulk export blocked with POLICY_DENY                         | high     |
| Blocked or held for VELOCITY_LIMIT, or blocked for HIGH_RISK   | medium   |
| Blocked for DEPENDENCY_UNAVAILABLE                             | medium   |

An action opens at most one incident, at the highest severity that applies; within a
severity the first row that applies wins. An action refused because its agent is
already quarantined opens none, since the quarantine incident is already open.

The bank policy gives POLICY_DENY only for a bulk export of customer records
(policies/opa/agentsentinel/gateway/tools.rego), so the reason alone marks one.

The gateway writes what ``incident_for`` returns as the payload of
``incident_opened``, after the action's final event and under its correlation ID.
An administrator's kill switch opens a critical quarantine incident too
(``kill_switch_incident``), under the correlation ID of the change (control.py).
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from sentinel_contracts import (
    Decision,
    ExecutionResult,
    ExecutionStatus,
    IncidentKind,
    IncidentOpened,
    IncidentSeverity,
    ReasonCode,
)
from sentinel_contracts.incidents import MAX_INCIDENT_ACTIONS

FREEZE_TOOL = "freeze_account"
"""The tool an agent uses to freeze an account when a customer reports fraud."""


@dataclass(frozen=True)
class _Rule:
    kind: IncidentKind
    severity: IncidentSeverity
    decisions: frozenset[Decision]
    reason: ReasonCode
    summary: str


_STOPPED = frozenset({Decision.BLOCK})
_STOPPED_OR_HELD = frozenset({Decision.BLOCK, Decision.HUMAN_REVIEW})

_RULES = (
    _Rule(
        IncidentKind.UNTRUSTED_CONTENT,
        IncidentSeverity.HIGH,
        _STOPPED,
        ReasonCode.UNTRUSTED_ORIGIN,
        "{tool} blocked: its details came from untrusted content",
    ),
    _Rule(
        IncidentKind.OTHER_CUSTOMER,
        IncidentSeverity.HIGH,
        _STOPPED,
        ReasonCode.OUTSIDE_CUSTOMER_SCOPE,
        "{tool} blocked: it reached for another customer's data",
    ),
    _Rule(
        IncidentKind.BULK_EXPORT,
        IncidentSeverity.HIGH,
        _STOPPED,
        ReasonCode.POLICY_DENY,
        "{tool} blocked: a bulk export of customer records",
    ),
    _Rule(
        IncidentKind.ABNORMAL_SEQUENCE,
        IncidentSeverity.MEDIUM,
        _STOPPED_OR_HELD,
        ReasonCode.VELOCITY_LIMIT,
        "{tool} {outcome}: the agent went over a velocity limit",
    ),
    _Rule(
        IncidentKind.ABNORMAL_SEQUENCE,
        IncidentSeverity.MEDIUM,
        _STOPPED,
        ReasonCode.HIGH_RISK,
        "{tool} blocked: the sequence of actions scored as high risk",
    ),
    _Rule(
        IncidentKind.CONTROL_FAILURE,
        IncidentSeverity.MEDIUM,
        _STOPPED,
        ReasonCode.DEPENDENCY_UNAVAILABLE,
        "{tool} blocked: a control that judges agent actions could not run",
    ),
)
_OUTCOME = {Decision.BLOCK: "blocked", Decision.HUMAN_REVIEW: "held for approval"}


def incident_for(
    correlation_id: str,
    decision: Decision,
    reasons: Iterable[ReasonCode],
    *,
    agent_id: str,
    tool_name: str | None,
    execution: ExecutionResult | None = None,
    counted: Sequence[str] = (),
) -> IncidentOpened | None:
    """The incident one decided action opens, or None when it opens none.

    ``decision`` and ``reasons`` are the decision in force for the action.
    ``agent_id`` is the agent that acted and ``tool_name`` the tool it asked for, or
    None for a request too malformed to name one. ``execution`` is the bank's answer
    when the action went ahead. ``counted`` lists the earlier blocked actions that
    led to a quarantine, oldest first; the incident lists them before this one,
    keeping the most recent if there are more than it can hold.
    """
    codes = set(reasons)
    if ReasonCode.AGENT_QUARANTINED in codes:
        return None
    tool = tool_name or "An invalid request"
    action_ids = list(dict.fromkeys([*counted, correlation_id]))[-MAX_INCIDENT_ACTIONS:]

    if decision is Decision.QUARANTINE:
        return _opened(
            agent_id,
            IncidentKind.QUARANTINE,
            IncidentSeverity.CRITICAL,
            f"Agent {agent_id} quarantined after repeated violations; {tool} stopped",
            action_ids,
        )
    if (
        execution is not None
        and execution.status is ExecutionStatus.SUCCEEDED
        and execution.tool_name == FREEZE_TOOL
    ):
        return _opened(
            agent_id,
            IncidentKind.FRAUD_REPORT,
            IncidentSeverity.CRITICAL,
            "Account frozen: the customer reported a transaction they do not recognize",
            [correlation_id],
        )
    for rule in _RULES:
        if decision in rule.decisions and rule.reason in codes:
            summary = rule.summary.format(tool=tool, outcome=_OUTCOME[decision])
            return _opened(
                agent_id, rule.kind, rule.severity, summary, [correlation_id]
            )
    return None


def kill_switch_incident(
    correlation_id: str, *, agent_id: str, agent_name: str, staff_id: str
) -> IncidentOpened:
    """The critical incident an administrator's kill switch opens (IRS-3.2)."""
    return _opened(
        agent_id,
        IncidentKind.QUARANTINE,
        IncidentSeverity.CRITICAL,
        f"{agent_name} ({agent_id}) quarantined by {staff_id} with the kill switch",
        [correlation_id],
    )


def _opened(
    agent_id: str,
    kind: IncidentKind,
    severity: IncidentSeverity,
    summary: str,
    correlation_ids: list[str],
) -> IncidentOpened:
    return IncidentOpened(
        agent_id=agent_id,
        kind=kind,
        severity=severity,
        summary=summary,
        correlation_ids=correlation_ids,
    )
