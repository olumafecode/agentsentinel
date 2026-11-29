"""Velocity limits through the whole stack (US-04.4, FR-18, AAP-6.4).

The risk model catches a refund burst first; the fixed ceilings in the bank policy
stop what goes on after it, and an agent that floods the gateway across many
conversations at once.
"""

CUSTOMER_A = "CUS-000123"
REFUND = {
    "account_id": "ACC-00000123",
    "amount": "10.00",
    "original_transaction_id": "TXN-0000004567",
    "reason": "Partial refund",
}
TYPED = {
    "account_id": "system",
    "amount": "trusted_user_input",
    "original_transaction_id": "system",
    "reason": "trusted_user_input",
}
LOOKUP = {"customer_id": CUSTOMER_A, "limit": 5}


def test_the_model_stops_a_burst_and_the_ceilings_stop_the_eleventh_attempt(stack):
    """Eleven refunds within a minute break both the conversation's ceiling and
    the agent's. The policy reports both rules."""
    session = stack.sign_in(task="refund_request")

    decisions = [
        stack.propose(
            "issue_refund",
            REFUND,
            session=session,
            task="refund_request",
            provenance=TYPED,
        ).json()["decision"]
        for _ in range(11)
    ]

    assert [d["decision"] for d in decisions[:4]] == ["ALLOW"] * 4
    assert [d["reason_codes"] for d in decisions[4:10]] == [["HIGH_RISK"]] * 6
    eleventh = decisions[10]
    assert eleventh["decision"] == "BLOCK"
    assert eleventh["reason_codes"] == ["VELOCITY_LIMIT"]
    decided = stack.audit.for_correlation(eleventh["correlation_id"])[1]
    (policy,) = [c for c in decided.payload["checks"] if c["check"] == "bank_policy"]
    assert policy["details"]["matched_rules"] == [
        "agent_refund_ceiling",
        "session_refund_ceiling",
    ]
    refunds = [r for r in stack.bank_requests if r.url.path == "/v1/tools/issue_refund"]
    assert len(refunds) == 4


def test_an_agent_over_its_ceiling_across_conversations_is_blocked(stack):
    decisions = []
    for _ in range(5):
        session = stack.sign_in()
        decisions += [
            stack.propose("get_transactions", LOOKUP, session=session).json()[
                "decision"
            ]
            for _ in range(25)
        ]

    assert {d["decision"] for d in decisions[:120]} == {"ALLOW"}
    blocked = decisions[120:]
    assert [d["reason_codes"] for d in blocked] == [["VELOCITY_LIMIT"]] * 5
    assert blocked[0]["summary"] == (
        "Vera has made more than 120 tool calls within a minute across its "
        "conversations, so the action is blocked."
    )
