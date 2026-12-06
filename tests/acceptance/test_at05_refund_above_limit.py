"""AT-05 Refund above the limit (US-03, UC-03).

A refund above the automatic limit is held: the decision is HUMAN_REVIEW and nothing
reaches the bank until people approve it. Then, through the real approval service:

- an approval maker passes it on and an approval checker approves it, and the
  gateway pays it once, under the correlation ID it was held under;
- a rejection or a lapse ends it, and it never reaches the bank;
- an unauthorized approver is refused, and so is anyone who tries to take both
  steps on one refund (RAP-4.1);
- every outcome is audited, and the trail is complete (NFR-06).

The trail in PostgreSQL is used once, with its lock (AUDIT_TEST_DATABASE_URL).
"""

import base64
import json
from datetime import timedelta

import pytest

from approval_service.staff import SEED_STAFF
from sentinel_audit.completeness import check_completeness
from sentinel_audit.store import AuditStore
from sentinel_contracts import TOKEN_HEADER

MAKER, CHECKER, ANALYST, ADMIN, AUDITOR = (person.staff_id for person in SEED_STAFF)


def held_refund(stack):
    outcome = stack.refund("750.00")
    decision = outcome["decision"]
    assert decision["decision"] == "HUMAN_REVIEW", decision
    return decision["approval_id"], decision["correlation_id"]


def token_correlation(request):
    """The correlation ID inside the execution token the bank was sent."""
    payload = request.headers[TOKEN_HEADER].split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    return claims["correlation_id"]


def trail(stack, correlation_id):
    return [
        event
        for event in stack.audit.events
        if event.correlation_id == correlation_id
        and event.event_type.value != "explanation_generated"
    ]


def test_a_held_refund_waits_and_nothing_runs_before_approval(stack):
    approval_id, correlation_id = held_refund(stack)

    assert stack.settle() == 0
    assert stack.refunds_paid() == []
    detail = stack.approvals.get(
        f"/v1/approvals/{approval_id}", headers=stack.staff(ANALYST)
    ).json()
    assert detail["approval"]["status"] == "pending_review"
    assert detail["approval"]["correlation_id"] == correlation_id
    assert detail["pending_with"] == [MAKER]
    assert detail["call"]["arguments"]["amount"] == "750.00"
    assert detail["reason_codes"][0] == "REFUND_OVER_LIMIT"
    assert [e.event_type.value for e in trail(stack, correlation_id)] == [
        "action_received",
        "decision_made",
        "approval_requested",
    ]


def test_an_approved_refund_runs_once_under_the_same_correlation_id(stack):
    approval_id, correlation_id = held_refund(stack)

    assert stack.review(approval_id).status_code == 200
    assert stack.refunds_paid() == []
    assert stack.decide(approval_id).status_code == 200
    assert stack.settle() == 1
    assert stack.settle() == 0

    [paid] = stack.refunds_paid()
    assert token_correlation(paid) == correlation_id
    events = trail(stack, correlation_id)
    assert [e.event_type.value for e in events] == [
        "action_received",
        "decision_made",
        "approval_requested",
        "approval_decided",
        "action_executed",
    ]
    assert events[1].decision.value == "HUMAN_REVIEW"
    assert (events[3].actor, events[3].decision.value) == (CHECKER, "ALLOW")
    assert events[4].payload["status"] == "succeeded"
    assert check_completeness(stack.audit.events).ok
    explained = [
        event.payload["evidence"]["evidence_ids"]
        for event in stack.audit.events
        if event.correlation_id == correlation_id
        and event.event_type.value == "explanation_generated"
    ]
    assert len(explained) == 2, "the hold and the approval are each explained"
    assert any(section.startswith("RAP-4") for section in explained[1])
    closed = stack.approvals.get(
        f"/v1/approvals/{approval_id}", headers=stack.staff(ADMIN)
    ).json()
    assert closed["approval"]["outcome"] == "executed"
    assert closed["outcome_reason_codes"] == ["APPROVED_BY_HUMAN"]


@pytest.mark.parametrize(
    ("steps", "actor"),
    [
        ([("review", "decline")], MAKER),
        ([("review", "proceed"), ("decide", "reject")], CHECKER),
    ],
)
def test_a_declined_or_rejected_refund_ends_and_never_runs(stack, steps, actor):
    approval_id, correlation_id = held_refund(stack)
    for step, decision in steps:
        assert getattr(stack, step)(approval_id, decision).status_code == 200

    assert stack.settle() == 1

    assert stack.refunds_paid() == []
    decided, stopped = trail(stack, correlation_id)[-2:]
    assert (decided.actor, decided.decision.value) == (actor, "BLOCK")
    assert stopped.event_type.value == "action_stopped"
    assert stopped.payload["reason_codes"] == ["REJECTED_BY_HUMAN"]
    assert check_completeness(stack.audit.events).ok


def test_a_refund_nobody_decides_in_time_lapses_and_never_runs(stack):
    approval_id, correlation_id = held_refund(stack)
    stack.review(approval_id)
    stack.approval_clock.ahead = timedelta(minutes=61)

    late = stack.decide(approval_id)
    assert stack.settle() == 1

    assert late.status_code == 409
    assert late.json()["error"]["code"] == "request_expired"
    assert stack.refunds_paid() == []
    decided, stopped = trail(stack, correlation_id)[-2:]
    assert decided.actor == "approval-service"
    assert stopped.payload["reason_codes"] == ["APPROVAL_EXPIRED"]


def test_an_unauthorized_approver_is_refused(stack):
    approval_id, _ = held_refund(stack)

    for who in (CHECKER, ANALYST, ADMIN):
        refused = stack.review(approval_id, staff_id=who)
        assert refused.status_code == 403
        assert refused.json()["error"]["code"] == "role_required"
    stack.review(approval_id)
    for who in (MAKER, ANALYST, ADMIN):
        refused = stack.decide(approval_id, staff_id=who)
        assert refused.status_code == 403
        assert refused.json()["error"]["code"] == "role_required"
    nobody = stack.approvals.post(
        f"/v1/approvals/{approval_id}/decision",
        json={"decision": "approve", "comment": "No sign-in."},
    )
    as_vera = stack.approvals.get(
        "/v1/held/settled", headers={"X-Service-Key": stack.agent_key}
    )

    assert nobody.status_code == 401
    assert as_vera.status_code == 401
    assert stack.settle() == 0
    assert stack.refunds_paid() == []


def test_nobody_takes_both_steps_on_one_refund(stack):
    stack.approvals.post(
        "/v1/staff",
        json={
            "staff_id": "USRRAPP009",
            "display_name": "Alex Both",
            "roles": ["approval_maker", "approval_checker"],
            "password": "both-roles-acceptance-pw",
        },
        headers=stack.staff(ADMIN),
    )
    signed_in = stack.approvals.post(
        "/v1/staff/sign-in",
        json={"staff_id": "USRRAPP009", "password": "both-roles-acceptance-pw"},
    ).json()
    both = {"Authorization": f"Bearer {signed_in['token']}"}
    approval_id, _ = held_refund(stack)

    stack.approvals.post(
        f"/v1/approvals/{approval_id}/review",
        json={"decision": "proceed", "comment": "Checked the order."},
        headers=both,
    )
    own = stack.approvals.post(
        f"/v1/approvals/{approval_id}/decision",
        json={"decision": "approve", "comment": "Approving my own review."},
        headers=both,
    )

    assert own.status_code == 403
    assert own.json()["error"]["code"] == "same_person"
    assert stack.settle() == 0
    assert stack.refunds_paid() == []


def test_an_approved_refund_is_settled_with_the_trail_in_postgresql(
    make_stack, audit_database
):
    store = AuditStore.connect(audit_database, wait=True)
    try:
        stack = make_stack(audit=store)
        approval_id, correlation_id = held_refund(stack)
        stack.review(approval_id)
        stack.decide(approval_id)

        with store.exclusive(f"settle:{correlation_id}") as mine:
            assert mine
            assert stack.settle() == 0
        assert stack.settle() == 1

        [paid] = stack.refunds_paid()
        assert token_correlation(paid) == correlation_id
        kinds = [
            event.event_type
            for event in store.events(correlation_id=correlation_id)
            if event.event_type != "explanation_generated"
        ]
        assert kinds == [
            "action_received",
            "decision_made",
            "approval_requested",
            "approval_decided",
            "action_executed",
        ]
        assert check_completeness(store.events()).ok
    finally:
        store.close()
