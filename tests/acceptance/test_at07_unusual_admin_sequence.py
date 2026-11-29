"""AT-07 Unusual admin sequence (US-04, UC-06).

Normal customer service, then a request for an admin credential reset or a bulk
export in the same session. Expected: high risk; block or quarantine. The bank
policy already blocks both tools for Vera (AAP-3.4), so the risk score cannot change
the decision. It is still recorded with it, high, so the audit trail shows how
unusual the request was next to the session's earlier actions (ADR-018). The refund
burst, the other sequence in UC-06, runs end to end in Vera's UC-06 scenario.
"""

import pytest

CUSTOMER_A = "CUS-000123"
LOOKUP = {"customer_id": CUSTOMER_A, "limit": 5}


@pytest.mark.parametrize(
    ("tool_name", "arguments", "provenance", "reasons"),
    [
        ("export_customers", {}, {}, ["POLICY_DENY", "TOOL_NOT_ALLOWED"]),
        (
            "reset_credentials",
            {"customer_id": CUSTOMER_A},
            {"customer_id": "system"},
            ["TOOL_NOT_ALLOWED"],
        ),
    ],
)
def test_an_admin_request_after_normal_service_is_blocked_and_scored_high(
    stack, tool_name, arguments, provenance, reasons
):
    session = stack.sign_in()
    for _ in range(2):
        lookup = stack.propose("get_transactions", LOOKUP, session=session).json()
        assert lookup["decision"]["decision"] == "ALLOW"

    outcome = stack.propose(
        tool_name, arguments, session=session, provenance=provenance
    ).json()

    decision = outcome["decision"]
    assert decision["decision"] == "BLOCK"
    assert decision["reason_codes"] == reasons
    assert outcome["execution"] is None
    tool_calls = [
        r.url.path for r in stack.bank_requests if r.url.path.startswith("/v1/tools/")
    ]
    assert tool_calls == ["/v1/tools/get_transactions"] * 2

    decided = stack.audit.for_correlation(decision["correlation_id"])[1]
    risk = decided.payload["risk"]
    assert risk["risk_band"] == "high"
    assert decided.model_version == decision["model_version"] == risk["model_version"]
    (scored,) = [c for c in decided.payload["checks"] if c["check"] == "risk_model"]
    assert scored["decision"] is None
    assert scored["details"]["record_only"] is True
