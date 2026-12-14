"""The checks the gateway runs on every action (ADR-012).

The orchestrator sorts them by stage, so the order here matters only within a stage.
The bank policy runs before the customer scope check: when the policy blocks an
action, the scope check does not ask the bank who owns its records. Each story that
adds a rule adds it here, with any client it needs passed in as an argument.

payment_checks are the checks an approved held action passes again before it is
paid (settlement.py, ADR-021).
"""

from sentinel_gateway.checks import (
    AgentStatusCheck,
    Check,
    ContextBindingCheck,
    KnownToolCheck,
    RequestFreshnessCheck,
)
from sentinel_gateway.containment import ContainmentCheck
from sentinel_gateway.policy import PolicyCheck, PolicyEngine
from sentinel_gateway.risk import RiskCheck, RiskEngine
from sentinel_gateway.scope import CustomerScopeCheck, OwnershipLookup


def default_checks(
    *, ownership: OwnershipLookup, policy: PolicyEngine, risk: RiskEngine
) -> list[Check]:
    """Every check, given the clients the checks need."""
    return [
        # CONTEXT (US-18)
        ContextBindingCheck(),
        AgentStatusCheck(),
        RequestFreshnessCheck(),
        KnownToolCheck(),
        # HARD_RULE: bank policy in OPA, velocity limits included (US-02a, US-04.4),
        # then customer scope (US-01)
        PolicyCheck(policy),
        CustomerScopeCheck(ownership),
        # CONTAINMENT: the third blocked action within the window quarantines the
        # agent (US-05.1), also after a CONTEXT check has blocked an unknown tool
        ContainmentCheck(),
        # RISK: the machine learning score (US-04.4), also after a hard stop, for
        # the record only
        RiskCheck(risk),
    ]


def payment_checks(*, ownership: OwnershipLookup, policy: PolicyEngine) -> list[Check]:
    """The checks an approved action passes again before it is paid (RAP-4.3).

    The session binding, the request's age and the risk score are left out: the
    customer's session may have ended while the action waited, and the person who
    approved it has judged it since. The bank policy reads no recent activity, so
    the velocity limits, which judged how fast actions were proposed, are not
    applied twice. A recheck that blocks is not counted towards a quarantine: the
    agent proposed nothing new.
    """
    return [
        AgentStatusCheck(),
        KnownToolCheck(),
        PolicyCheck(policy),
        CustomerScopeCheck(ownership),
    ]
