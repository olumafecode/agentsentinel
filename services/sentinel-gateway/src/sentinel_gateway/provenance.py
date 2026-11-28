"""The origin of each sensitive argument, recorded with every decision (US-02b, FR-05).

Vera's runtime labels where each argument value came from: what the customer typed,
the bank's own records, or untrusted content such as a forwarded email (ADR-016).
The bank policy in OPA decides what an untrusted sensitive value means (rule
untrusted_sensitive_argument in policies/opa). This module records, for the audit
trail, the origin of every sensitive argument an action has: its label, or
``unlabelled`` when Vera sent none, which the policy treats as untrusted.
"""

from sentinel_contracts import ProtectedActionRequest
from sentinel_gateway.registry import ToolProfile

UNLABELLED = "unlabelled"
"""No label was sent: Vera could not trace the value to any source."""


def sensitive_origins(
    request: ProtectedActionRequest, tool: ToolProfile | None
) -> dict[str, str]:
    """The origin of each sensitive argument in ``request``, by argument name.

    Empty for a tool the gateway does not know, or one without sensitive arguments.
    """
    if tool is None:
        return {}
    return {
        name: (
            request.provenance_labels[name].value
            if name in request.provenance_labels
            else UNLABELLED
        )
        for name in tool.sensitive_parameters
        if name in request.arguments
    }
