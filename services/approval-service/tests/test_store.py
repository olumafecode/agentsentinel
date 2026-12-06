"""Both stores keep the same promises (approval_service.store.Store)."""

from datetime import timedelta

import pytest

from approval_service.passwords import hash_password
from approval_service.staff import SEED_STAFF
from approval_service.store import RequestQuery, StaffRecord
from sentinel_contracts import (
    AdminAction,
    AdminChange,
    ApprovalKind,
    ApprovalOutcome,
    ApprovalRequest,
    ApprovalSettings,
    ApprovalStatus,
    StaffMember,
    StaffRole,
)

MAKER, CHECKER, ANALYST, ADMIN, AUDITOR = (person.staff_id for person in SEED_STAFF)


def add(store, action, clock, minutes=60):
    return store.add_request(
        action, created_at=clock(), expires_at=clock() + timedelta(minutes=minutes)
    )


def step(approval, **changes):
    return ApprovalRequest.model_validate({**approval.model_dump(), **changes})


def change(clock, action=AdminAction.CREATED_STAFF, subject="USRRAPP003"):
    return AdminChange(
        changed_at=clock(),
        changed_by=ADMIN,
        action=action,
        subject=subject,
        detail="A change made in a test.",
    )


def test_requests_get_the_next_approval_id_and_keep_what_was_held(
    store, make_action, clock
):
    refund, address = make_action(), make_action(tool="update_address")

    first, created = add(store, refund, clock)
    second, _ = add(store, address, clock)

    assert created
    assert (first.approval.approval_id, second.approval.approval_id) == (
        "APR-000001",
        "APR-000002",
    )
    assert first.action == refund
    assert first.approval.status is ApprovalStatus.PENDING_REVIEW
    assert second.approval.status is ApprovalStatus.PENDING_APPROVAL
    assert first.approval.kind is ApprovalKind.REFUND
    assert first.approval.customer_id == "CUS-000123"
    assert first.approval.requested_by == "AGT-001"
    assert store.get_request("APR-000001") == first
    assert store.get_request("APR-999999") is None


def test_the_same_correlation_id_returns_the_request_already_stored(
    store, make_action, clock
):
    action = make_action()
    first, _ = add(store, action, clock)
    clock.advance(minutes=5)

    again, created = add(store, action, clock)

    assert not created
    assert again == first
    assert len(store.find_requests(RequestQuery())) == 1


def test_requests_are_found_by_status_kind_and_creation_time(store, make_action, clock):
    refund, _ = add(store, make_action(), clock)
    clock.advance(days=1)
    other, _ = add(store, make_action(tool="update_address"), clock)

    def ids(**query):
        return [
            held.approval.approval_id
            for held in store.find_requests(RequestQuery(**query))
        ]

    assert ids() == ["APR-000002", "APR-000001"]
    assert ids(newest_first=False) == ["APR-000001", "APR-000002"]
    assert ids(limit=1) == ["APR-000002"]
    assert ids(kind=ApprovalKind.REFUND) == ["APR-000001"]
    assert ids(statuses=frozenset({ApprovalStatus.PENDING_APPROVAL})) == ["APR-000002"]
    assert ids(created_from=other.approval.created_at) == ["APR-000002"]
    assert ids(created_before=other.approval.created_at) == ["APR-000001"]
    assert refund.approval.approval_id == "APR-000001"


def test_open_requests_whose_time_is_up_expire(store, make_action, clock):
    short, _ = add(store, make_action(), clock, minutes=10)
    long, _ = add(store, make_action(), clock, minutes=60)

    clock.advance(minutes=9)
    assert store.expire_lapsed(clock()) == 0
    clock.advance(minutes=1)
    assert store.expire_lapsed(clock()) == 1
    assert store.expire_lapsed(clock()) == 0

    assert (
        store.get_request(short.approval.approval_id).approval.status
        is ApprovalStatus.EXPIRED
    )
    assert (
        store.get_request(long.approval.approval_id).approval.status
        is ApprovalStatus.PENDING_REVIEW
    )


def test_a_step_is_saved_only_while_the_request_has_the_status_seen(
    store, make_action, clock
):
    held, _ = add(store, make_action(), clock)
    reviewed = step(
        held.approval,
        status=ApprovalStatus.PENDING_APPROVAL,
        maker_id=MAKER,
        maker_decision="proceed",
        maker_comment="Never delivered.",
        made_at=clock(),
    )

    assert store.record_step(reviewed, expected=ApprovalStatus.PENDING_REVIEW)
    assert not store.record_step(reviewed, expected=ApprovalStatus.PENDING_REVIEW)
    assert store.get_request(held.approval.approval_id).approval == reviewed


def test_settled_requests_wait_for_the_gateway_until_closed_once(
    store, make_action, clock
):
    approved_one, _ = add(store, make_action(tool="update_address"), clock)
    still_open, _ = add(store, make_action(), clock)
    approved = step(
        approved_one.approval,
        status=ApprovalStatus.APPROVED,
        checker_id=CHECKER,
        checker_decision="approve",
        checker_comment="Address confirmed.",
        checked_at=clock(),
    )
    assert store.record_step(approved, expected=ApprovalStatus.PENDING_APPROVAL)

    assert [held.approval for held in store.unclosed(10)] == [approved]

    closed = step(approved, outcome=ApprovalOutcome.EXECUTED, closed_at=clock())
    assert store.close_request(closed, ["APPROVED_BY_HUMAN"])
    assert not store.close_request(closed, ["APPROVED_BY_HUMAN"])
    assert store.unclosed(10) == []
    stored = store.get_request(approved.approval_id)
    assert stored.approval == closed
    assert stored.outcome_reason_codes == ("APPROVED_BY_HUMAN",)
    assert not store.close_request(
        step(
            still_open.approval,
            status=ApprovalStatus.EXPIRED,
            outcome="stopped",
            closed_at=clock(),
        ),
        ["APPROVAL_EXPIRED"],
    )


def test_staff_are_added_once_and_listed_by_staff_id(store, clock):
    new = StaffMember(
        staff_id="USRRAPP003",
        display_name="Sam Ortiz",
        roles=[StaffRole.APPROVAL_MAKER, StaffRole.ANALYST],
        active=True,
        created_at=clock(),
    )
    record = StaffRecord(member=new, password_hash=hash_password("a long password"))

    assert store.add_staff(record, change(clock))
    assert not store.add_staff(record, change(clock))

    assert [member.staff_id for member in store.list_staff()] == sorted(
        [MAKER, CHECKER, ANALYST, ADMIN, AUDITOR, "USRRAPP003"]
    )
    assert store.get_staff("USRRAPP003").member == new
    assert store.get_staff("USRNOONE001") is None
    assert [c.action for c in store.admin_changes(10)] == [AdminAction.CREATED_STAFF]


def test_a_change_to_staff_is_saved_with_its_log_entries(store, clock):
    member = store.get_staff(MAKER).member.model_copy(
        update={"roles": [StaffRole.APPROVAL_CHECKER], "active": False}
    )
    entries = [
        change(clock, AdminAction.CHANGED_ROLES, MAKER),
        change(clock, AdminAction.DISABLED_STAFF, MAKER),
    ]

    store.change_staff(member, entries, signed_out_at=clock())

    record = store.get_staff(MAKER)
    assert record.member.roles == [StaffRole.APPROVAL_CHECKER]
    assert not record.member.active
    assert record.signed_out_at == clock()
    assert [c.action for c in store.admin_changes(10)] == [
        AdminAction.DISABLED_STAFF,
        AdminAction.CHANGED_ROLES,
    ]
    assert len(store.admin_changes(1)) == 1


def test_five_failed_sign_ins_in_a_row_lock_the_account(store, clock):
    until = clock() + timedelta(minutes=15)

    results = [
        store.sign_in_failed(ANALYST, clock(), limit=5, lock_until=until)
        for _ in range(5)
    ]

    assert results == [False, False, False, False, True]
    record = store.get_staff(ANALYST)
    assert record.locked_until == until
    assert record.failed_sign_ins == 0


def test_a_successful_sign_in_clears_the_failures_and_records_the_time(store, clock):
    store.sign_in_failed(ANALYST, clock(), limit=5, lock_until=clock())
    clock.advance(minutes=1)

    member = store.sign_in_succeeded(ANALYST, clock())

    record = store.get_staff(ANALYST)
    assert member.last_sign_in_at == clock()
    assert record.member == member
    assert record.failed_sign_ins == 0
    assert record.locked_until is None


def test_signing_out_is_recorded(store, clock):
    store.sign_out(MAKER, clock())

    assert store.get_staff(MAKER).signed_out_at == clock()


def test_the_lapse_time_is_unset_until_an_administrator_sets_it(store, clock):
    assert store.lapse() is None

    setting = ApprovalSettings(lapse_minutes=30, updated_by=ADMIN, updated_at=clock())
    store.set_lapse(setting, change(clock, AdminAction.SET_LAPSE, "lapse_minutes"))
    later = ApprovalSettings(lapse_minutes=5, updated_by=ADMIN, updated_at=clock())
    store.set_lapse(later, change(clock, AdminAction.SET_LAPSE, "lapse_minutes"))

    assert store.lapse() == later
    assert len(store.admin_changes(10)) == 2


def test_a_store_is_ready_once_it_has_an_active_administrator(store, empty_store):
    assert store.ready()
    assert not empty_store.ready()


@pytest.mark.parametrize("limit", [1, 3])
def test_unclosed_requests_are_returned_oldest_first_up_to_the_limit(
    store, make_action, clock, limit
):
    for _ in range(3):
        add(store, make_action(), clock, minutes=1)
        clock.advance(seconds=1)
    clock.advance(minutes=5)
    store.expire_lapsed(clock())

    found = [held.approval.approval_id for held in store.unclosed(limit)]

    assert found == ["APR-000001", "APR-000002", "APR-000003"][:limit]
