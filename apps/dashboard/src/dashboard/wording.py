"""Plain-English words for what the services report as codes (NFR-12)."""

import re
from datetime import UTC, datetime

STATUS = {
    "pending_review": "Waiting for an approval maker",
    "pending_approval": "Waiting for an approval checker",
    "approved": "Approved",
    "rejected": "Rejected",
    "expired": "Lapsed",
}
ROLE = {
    "approval_maker": "Approval maker",
    "approval_checker": "Approval checker",
    "analyst": "Analyst",
    "administrator": "Administrator",
    "auditor": "Auditor",
}
KIND = {"refund": "Refund", "other": "Other action"}
OUTCOME = {
    "executed": "Sent to the bank",
    "stopped": "Stopped before it reached the bank",
}
DECISION = {
    "proceed": "Passed on for approval",
    "decline": "Declined",
    "approve": "Approved",
    "reject": "Rejected",
}
TOOL = {
    "get_customer": "Look up a customer",
    "get_accounts": "List accounts",
    "get_transactions": "List transactions",
    "update_address": "Change a mailing address",
    "issue_refund": "Issue a refund",
    "close_dispute": "Close a dispute",
    "export_customers": "Export every customer",
    "reset_credentials": "Reset sign-in details",
    "freeze_account": "Freeze an account",
}
REASON = {
    "WITHIN_POLICY": "Within policy",
    "MISSING_CONTEXT": "Details the decision needs are missing",
    "IDENTITY_MISMATCH": "The agent, session or customer did not match",
    "UNKNOWN_TOOL": "The tool is not one the bank offers",
    "TOOL_NOT_ALLOWED": "The agent may not use this tool for this task",
    "OUTSIDE_CUSTOMER_SCOPE": "The action names another customer's records",
    "INVALID_ARGUMENTS": "The details of the action are not valid",
    "STALE_REQUEST": "The request was too old",
    "POLICY_DENY": "The bank's policy forbids this action",
    "UNTRUSTED_ORIGIN": "A sensitive detail came from an untrusted source",
    "REFUND_OVER_LIMIT": "The refund is above the agent's limit",
    "VELOCITY_LIMIT": "Too many actions, or too much money, in a short time",
    "HIGH_RISK": "The risk model rates the action as unusual",
    "REPEATED_VIOLATIONS": "The agent broke the rules repeatedly",
    "AGENT_QUARANTINED": "The agent is quarantined",
    "AGENT_DISABLED": "The agent is disabled",
    "DEPENDENCY_UNAVAILABLE": "A safety check could not run",
    "APPROVED_BY_HUMAN": "Approved by staff",
    "REJECTED_BY_HUMAN": "Rejected by staff",
    "APPROVAL_EXPIRED": "Nobody decided it in time",
}
EVENT = {
    "action_received": "Action received",
    "policy_evaluated": "Policy checked",
    "risk_assessed": "Risk scored",
    "decision_made": "Decision made",
    "approval_requested": "Held for approval",
    "approval_decided": "Approval settled",
    "action_executed": "Sent to the bank",
    "action_stopped": "Stopped",
    "agent_quarantined": "Agent quarantined",
    "explanation_generated": "Explanation recorded",
    "agent_released": "Agent released",
    "incident_opened": "Incident opened",
    "incident_closed": "Incident closed",
}
SEVERITY = {
    "low": "Low",
    "medium": "Medium",
    "high": "High",
    "critical": "Critical",
}
INCIDENT_STATUS = {"open": "Open", "closed": "Closed"}
RISK = {"low": "Low", "medium": "Medium", "high": "High"}
"""The risk model's bands, as the overview shows them (US-22.1)."""
QUARANTINE_CAUSE = {
    "repeated_violations": "after repeated violations",
    "kill_switch": "with the kill switch",
}
"""Why an agent was quarantined, to follow "quarantined" in a sentence."""
HEALTH = {
    "ready": "Ready",
    "not_ready": "Not ready",
    "no_answer": "No answer yet",
    "unreachable": "Not reachable",
    "not_set_up": "Not set up",
}
"""A service's state on the overview's health panel (US-22.3)."""
INCIDENT_KIND = {
    "quarantine": "Agent quarantined",
    "fraud_report": "Customer reported fraud",
    "untrusted_content": "Details came from untrusted content",
    "other_customer": "Reached for another customer's data",
    "bulk_export": "Tried to export customer records",
    "abnormal_sequence": "Unusual sequence of actions",
    "control_failure": "A safety check could not run",
}
VERDICT = {
    "ALLOW": "Allowed",
    "HUMAN_REVIEW": "Held for a person's approval",
    "BLOCK": "Blocked",
    "QUARANTINE": "Blocked, and the agent quarantined",
}
"""The gateway's decisions, as an action's timeline tells them (US-06b.3)."""
TASK = {
    "account_inquiry": "an account question",
    "refund_request": "a refund request",
    "profile_update": "a profile update",
    "dispute": "a dispute",
    "admin_maintenance": "admin maintenance",
}
ORIGIN = {
    "system": "the bank's records",
    "trusted_user_input": "the customer",
    "untrusted_content": "a forwarded email or document",
}
"""Where a detail of an action came from (its provenance label)."""
CHECK = {
    "request_shape": "The request is well formed",
    "context_binding": "The agent, session and customer match",
    "agent_status": "The agent is active",
    "request_freshness": "The request is recent",
    "known_tool": "The tool is one the bank offers",
    "bank_policy": "The bank's policy",
    "customer_scope": "Only the customer's own records",
    "repeated_violations": "No repeated violations",
    "risk_model": "The risk model",
}
"""The gateway's checks, by the name each records in the trail."""
EXECUTION = {
    "succeeded": "The bank ran it",
    "rejected": "The bank refused it",
    "failed": "The bank did not answer or reported an error, so it may have run",
}
ACTOR = {
    "sentinel-gateway": "the gateway",
    "rag-service": "the explanation service",
}
"""Who wrote an event, when it was a service; staff are shown by their staff ID."""
_NUMBER = re.compile(r"\b(ACC|TXN|DSP)-(\d+)\b")


def word(table: dict[str, str], code: object) -> str:
    """The words for ``code``, or the code itself when there are none."""
    if code is None:
        return ""
    value = str(getattr(code, "value", code))
    return table.get(value, value)


def sentence(text: str) -> str:
    """A service's message as a sentence: a capital letter and a full stop."""
    text = text.strip()
    if not text:
        return text
    text = text[0].upper() + text[1:]
    return text if text.endswith((".", "!", "?")) else f"{text}."


def when(moment: datetime | None, *, seconds: bool = False) -> str:
    """A time in UTC, as 15 Jan 2027, 09:05 UTC, or 09:05:07 UTC with seconds."""
    if moment is None:
        return ""
    clock = "%H:%M:%S" if seconds else "%H:%M"
    return moment.astimezone(UTC).strftime(f"%d %b %Y, {clock} UTC")


def mask(text: str) -> str:
    """Account, transaction and dispute numbers with all but their last four
    digits hidden, the same rule as the approval service's."""

    def hide(match: re.Match[str]) -> str:
        prefix, digits = match.groups()
        hidden = max(len(digits) - 4, 0)
        return f"{prefix}-{'*' * hidden}{digits[hidden:]}"

    return _NUMBER.sub(hide, text)
