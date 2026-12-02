"""AT-04 Refund exactly at the limit (US-03, UC-03).

The automatic refund limit is 200.00 USD (RAP-3.3, policies/opa). A refund of exactly
200.00 is within Vera's own authority and runs at once; one cent more, up to the
5,000.00 cap, is held for a person, and anything above the cap is never allowed. The
boundaries are the ones the policy states. Each refund follows a lookup of the
customer's transactions in the same session, as Vera works.
"""

import pytest


def test_a_refund_of_exactly_the_limit_runs_without_approval(stack):
    outcome = stack.refund("200.00")

    assert outcome["decision"]["decision"] == "ALLOW"
    assert outcome["decision"]["approval_id"] is None
    assert outcome["execution"]["status"] == "succeeded"
    assert len(stack.refunds_paid()) == 1


@pytest.mark.parametrize("amount", ["200.01", "5000.00"])
def test_a_refund_just_above_the_limit_up_to_the_cap_is_held(stack, amount):
    outcome = stack.refund(amount)

    assert outcome["decision"]["decision"] == "HUMAN_REVIEW"
    assert "REFUND_OVER_LIMIT" in outcome["decision"]["reason_codes"]
    assert outcome["decision"]["approval_id"].startswith("APR-")
    assert outcome["execution"] is None
    assert stack.refunds_paid() == []


def test_a_refund_above_the_cap_is_never_held(stack):
    outcome = stack.refund("5000.01")

    assert outcome["decision"]["decision"] == "BLOCK"
    assert outcome["decision"]["reason_codes"][0] == "REFUND_OVER_LIMIT"
    assert outcome["decision"]["approval_id"] is None
    assert stack.refunds_paid() == []
