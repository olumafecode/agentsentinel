"""A held refund decided on the dashboard's screens (US-03 #183, UC-03, AT-05).

UC-03 step 3: the approver sees the request, the amount, the reason, the risk score
and the policy that applies, in plain English (RAP-4.2), and decides on the screen.
The refund is the one AT-05 holds, the explanation is the real explanation
service's, and the gateway pays the refund once both people have decided.
"""

from approval_service.staff import SEED_STAFF

MAKER, CHECKER, ANALYST, ADMIN, AUDITOR = (person.staff_id for person in SEED_STAFF)


def held_refund(stack):
    decision = stack.refund("750.00")["decision"]
    assert decision["decision"] == "HUMAN_REVIEW", decision
    return decision["approval_id"], decision["correlation_id"]


def test_a_held_refund_is_decided_on_the_screens_and_then_paid(stack):
    approval_id, correlation_id = held_refund(stack)
    page = f"/approvals/{approval_id}"

    maker = stack.screens(MAKER)
    assert f'href="{page}"' in maker.open("/approvals")
    request = maker.open(page)
    assert "750.00" in request
    assert "ACC-****0123" in request
    assert "ACC-00000123" not in request
    assert "The refund is above the agent&#39;s limit" in request
    assert "Risk score <strong>" in request
    evidence = next(
        event.payload["evidence"]
        for event in stack.audit.events
        if event.correlation_id == correlation_id
        and event.event_type.value == "explanation_generated"
    )
    shown = evidence["plain_english_reason"].replace("'", "&#39;")
    assert f'<p class="explanation">{shown}</p>' in request
    for section_id in evidence["evidence_ids"]:
        assert f"<summary>{section_id} " in request

    review = maker.submit(
        page,
        f"{page}/review",
        {"decision": "proceed", "comment": "Order not delivered."},
    )
    assert review.status_code == 303
    assert stack.settle() == 0
    assert stack.refunds_paid() == []

    checker = stack.screens(CHECKER)
    assert f'href="{page}"' in checker.open("/approvals")
    assert "Passed on for approval" in checker.open(page)
    decision = checker.submit(
        page, f"{page}/decision", {"decision": "approve", "comment": "Amount matches."}
    )
    assert decision.status_code == 303

    assert stack.settle() == 1
    assert len(stack.refunds_paid()) == 1
    assert "Outcome: <strong>Sent to the bank</strong>" in checker.open(page)

    trail = stack.screens(ADMIN).open(f"/admin/audit?correlation_id={correlation_id}")
    for step in ("Held for approval", "Approval settled", "Sent to the bank"):
        assert step in trail
    assert "USRRAPP002" in trail


def test_only_the_right_roles_can_decide_on_the_screens(stack):
    approval_id, _ = held_refund(stack)
    page = f"/approvals/{approval_id}"

    analyst = stack.screens(ANALYST)
    assert "Record my" not in analyst.open(page)
    refused = analyst.submit(
        page, f"{page}/review", {"decision": "proceed", "comment": "Not my call."}
    )
    assert refused.status_code == 403

    checker = stack.screens(CHECKER)
    early = checker.submit(
        page, f"{page}/decision", {"decision": "approve", "comment": "Too early."}
    )
    assert early.status_code == 409
    assert "needs an approval maker&#39;s review first" in early.text

    assert stack.settle() == 0
    assert stack.refunds_paid() == []
