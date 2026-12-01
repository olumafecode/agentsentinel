"""Contracts between the gateway, the approval service and staff (US-03, ADR-020)."""

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from sentinel_contracts import (
    ApprovalClosure,
    ApprovalKind,
    ApprovalRequest,
    ApprovalStatus,
    CheckerReview,
    HeldAction,
    LapseSetting,
    MakerReview,
    NewStaffMember,
    ProtectedActionRequest,
    SettledApproval,
    StaffChange,
    StaffMember,
)
from sentinel_contracts.approvals import MAX_LAPSE_MINUTES

CORRELATION_ID = "3f2b8c1e-5a7d-4e9b-9c1a-2d4f6a8b0c1e"
CREATED = datetime(2027, 1, 15, 9, 0, tzinfo=UTC)

APPROVED = {
    "approval_id": "APR-000007",
    "correlation_id": CORRELATION_ID,
    "requested_by": "AGT-001",
    "customer_id": "CUS-000123",
    "tool_name": "issue_refund",
    "kind": "refund",
    "reason": "Refunds above 200.00 USD need a person's approval.",
    "status": "approved",
    "maker_id": "USRRAPP001",
    "maker_decision": "proceed",
    "maker_comment": "The order was never delivered.",
    "made_at": CREATED + timedelta(minutes=5),
    "checker_id": "USRRAPP002",
    "checker_decision": "approve",
    "checker_comment": "The amount matches the purchase.",
    "checked_at": CREATED + timedelta(minutes=9),
    "created_at": CREATED,
    "expires_at": CREATED + timedelta(hours=1),
}
NO_MAKER = dict.fromkeys(("maker_id", "maker_decision", "maker_comment", "made_at"))
NO_CHECKER = dict.fromkeys(
    ("checker_id", "checker_decision", "checker_comment", "checked_at")
)
REQUEST = {
    "correlation_id": CORRELATION_ID,
    "session_id": "SES-00000042",
    "agent_id": "AGT-001",
    "customer_scope": "CUS-000123",
    "task_type": "refund_request",
    "tool_name": "issue_refund",
    "arguments": {
        "account_id": "ACC-00000123",
        "amount": "750.00",
        "original_transaction_id": "TXN-0000004567",
        "reason": "Item not delivered",
    },
    "provenance_labels": {
        "account_id": "system",
        "amount": "trusted_user_input",
        "original_transaction_id": "system",
    },
    "requested_at": CREATED,
}


def approval(**changes):
    return ApprovalRequest.model_validate({**APPROVED, **changes})


@pytest.mark.parametrize(
    "changes",
    [
        {"status": "pending_review", **NO_MAKER, **NO_CHECKER},
        {"status": "pending_approval", **NO_CHECKER},
        {"status": "pending_approval", "kind": "other", **NO_MAKER, **NO_CHECKER},
        {"status": "rejected", "maker_decision": "decline", **NO_CHECKER},
        {"status": "rejected", "checker_decision": "reject"},
        {"status": "approved", "kind": "other", **NO_MAKER},
        {"status": "expired", **NO_CHECKER},
        {"status": "expired", **NO_MAKER, **NO_CHECKER},
        {"outcome": "executed", "closed_at": CREATED + timedelta(minutes=10)},
    ],
)
def test_every_stage_of_an_approval_is_valid(changes):
    approval(**changes)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"checker_comment": None}, "needs its ID, decision, comment and time"),
        ({"checker_id": "USRRAPP001"}, "must be different people"),
        ({"kind": "other"}, "only a refund has a maker's step"),
        ({"status": "pending_review"}, "do not match the status pending_review"),
        ({"status": "rejected"}, "do not match the status rejected"),
        ({"maker_decision": "decline"}, "do not match the status approved"),
        ({"checked_at": CREATED + timedelta(hours=2)}, "between created_at"),
        ({"made_at": CREATED + timedelta(minutes=10)}, "the maker's first"),
        ({"expires_at": CREATED}, "expires_at must be after created_at"),
        ({"outcome": "executed"}, "outcome and closed_at go together"),
        (
            {"status": "pending_approval", **NO_CHECKER, "outcome": "stopped",
             "closed_at": CREATED},
            "only a settled request has an outcome",
        ),
        (
            {"status": "rejected", "checker_decision": "reject", "outcome": "executed",
             "closed_at": CREATED},
            "only an approved request can be executed",
        ),
        ({"maker_comment": "ok"}, "at least 3 characters"),
        ({"checker_id": "USR-0003"}, "String should match pattern"),
    ],
)  # fmt: skip
def test_an_approval_that_breaks_the_rules_is_refused(changes, message):
    with pytest.raises(ValidationError, match=message):
        approval(**changes)


def test_an_open_request_lapses_at_its_expiry_time():
    pending = approval(status="pending_approval", **NO_CHECKER)

    assert not pending.lapsed(CREATED + timedelta(minutes=59))
    assert pending.lapsed(CREATED + timedelta(hours=1))
    assert not approval().lapsed(CREATED + timedelta(hours=2))


def test_a_held_refund_is_decided_in_two_steps_and_anything_else_in_one():
    refund = HeldAction(
        request=ProtectedActionRequest.model_validate(REQUEST),
        reason="Refunds above 200.00 USD need a person's approval.",
        reason_codes=["REFUND_OVER_LIMIT"],
        held_at=CREATED,
    )
    lookup = REQUEST | {"tool_name": "get_transactions", "arguments": {}}
    other = refund.model_copy(
        update={"request": ProtectedActionRequest.model_validate(lookup | {
            "provenance_labels": {}})}
    )  # fmt: skip

    assert refund.kind is ApprovalKind.REFUND
    assert other.kind is ApprovalKind.OTHER


def test_a_held_action_lists_each_reason_once_with_its_own_score():
    held = {
        "request": REQUEST,
        "reason": "The risk model rates this action as unusual.",
        "reason_codes": ["HIGH_RISK"],
        "risk": {
            "correlation_id": CORRELATION_ID,
            "model_version": "1.0.0",
            "feature_schema_version": "1.0.0",
            "risk_score": 0.55,
            "risk_band": "medium",
            "thresholds": {"review_threshold": 0.5, "block_threshold": 0.8},
            "top_features": ["log_amount"],
            "assessed_at": CREATED,
        },
        "held_at": CREATED,
    }
    HeldAction.model_validate(held)

    with pytest.raises(ValidationError, match="must not repeat"):
        HeldAction.model_validate(held | {"reason_codes": ["HIGH_RISK", "HIGH_RISK"]})
    other = held["risk"] | {"correlation_id": "0f2b8c1e-5a7d-4e9b-9c1a-2d4f6a8b0c1e"}
    with pytest.raises(ValidationError, match="belongs to another action"):
        HeldAction.model_validate(held | {"risk": other})


def test_a_settled_request_comes_back_with_its_own_call():
    settled = approval()
    request = ProtectedActionRequest.model_validate(REQUEST)

    SettledApproval(
        approval=settled, request=request, reason_codes=["REFUND_OVER_LIMIT"]
    )

    with pytest.raises(ValidationError, match="only a settled request"):
        SettledApproval(
            approval=approval(status="pending_approval", **NO_CHECKER),
            request=request,
            reason_codes=["REFUND_OVER_LIMIT"],
        )
    with pytest.raises(ValidationError, match="belongs to another request"):
        SettledApproval(
            approval=settled,
            request=request.model_copy(
                update={"correlation_id": "0f2b8c1e-5a7d-4e9b-9c1a-2d4f6a8b0c1e"}
            ),
            reason_codes=["REFUND_OVER_LIMIT"],
        )


def test_steps_need_a_reason_of_at_least_three_characters():
    MakerReview(decision="decline", comment="  Account closed  ")
    assert CheckerReview(decision="approve", comment="  Fine.  ").comment == "Fine."

    with pytest.raises(ValidationError):
        MakerReview(decision="proceed", comment="  ")
    with pytest.raises(ValidationError):
        CheckerReview(decision="allow", comment="Looks right")


def test_staff_have_usernames_and_distinct_roles():
    member = StaffMember(
        staff_id="USRRAPP001",
        display_name="Morgan Hale",
        roles=["approval_maker"],
        active=True,
        created_at=CREATED,
    )

    assert member.last_sign_in_at is None
    for bad in ({"staff_id": "usrrapp001"}, {"roles": ["analyst", "analyst"]}):
        with pytest.raises(ValidationError):
            StaffMember.model_validate(member.model_dump() | bad)


def test_a_new_member_of_staff_needs_a_long_password_and_a_role():
    fields = {
        "staff_id": "USRRAV002",
        "display_name": "Sam Ortiz",
        "roles": ["analyst"],
        "password": "correct-horse-battery",
    }
    NewStaffMember.model_validate(fields)

    for bad in ({"password": "short"}, {"roles": []}, {"staff_id": "USR-0004"}):
        with pytest.raises(ValidationError):
            NewStaffMember.model_validate(fields | bad)


def test_a_change_to_a_member_of_staff_must_change_something():
    StaffChange(active=False)
    StaffChange(roles=[])

    with pytest.raises(ValidationError, match="give roles, active or both"):
        StaffChange()


@pytest.mark.parametrize("minutes", [0, MAX_LAPSE_MINUTES + 1])
def test_the_lapse_time_stays_between_a_minute_and_a_day(minutes):
    LapseSetting(lapse_minutes=1)
    LapseSetting(lapse_minutes=MAX_LAPSE_MINUTES)

    with pytest.raises(ValidationError):
        LapseSetting(lapse_minutes=minutes)


def test_a_closure_records_its_reasons():
    ApprovalClosure(
        outcome="stopped", reason_codes=["APPROVAL_EXPIRED"], closed_at=CREATED
    )

    with pytest.raises(ValidationError):
        ApprovalClosure(outcome="stopped", reason_codes=[], closed_at=CREATED)


def test_open_statuses():
    assert {s for s in ApprovalStatus if s.open} == {
        ApprovalStatus.PENDING_REVIEW,
        ApprovalStatus.PENDING_APPROVAL,
    }
