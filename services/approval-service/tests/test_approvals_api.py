"""Staff decide held actions: a refund in two steps by two people, anything else in
one step by a checker (RAP-4.1, RAP-4.2, RAP-4.4, AAP-6.1)."""

import csv
import io

import pytest

from approval_service.postgres import PostgresStore
from approval_service.staff import SEED_STAFF
from approval_service.store import MemoryStore
from sentinel_contracts import ApprovalStatus

MAKER, CHECKER, ANALYST, ADMIN, AUDITOR = (person.staff_id for person in SEED_STAFF)


def error(response):
    return response.status_code, response.json()["error"]["code"]


def test_a_refund_is_passed_on_by_a_maker_and_approved_by_a_checker(
    api, make_action, clock
):
    approval_id = api.held(make_action())
    clock.advance(minutes=4)

    reviewed = api.review(approval_id)
    clock.advance(minutes=3)
    decided = api.decide(approval_id)

    assert reviewed.status_code == 200
    step = reviewed.json()
    assert step["approval"]["status"] == "pending_approval"
    assert step["approval"]["maker_id"] == MAKER
    assert step["approval"]["maker_comment"] == "The order was never delivered."
    assert step["pending_role"] == "approval_checker"
    assert step["pending_with"] == [CHECKER]
    final = decided.json()["approval"]
    assert final["status"] == "approved"
    assert final["checker_id"] == CHECKER
    assert final["made_at"].startswith("2027-01-15T09:04")
    assert final["checked_at"].startswith("2027-01-15T09:07")
    assert decided.json()["pending_role"] is None
    assert decided.json()["pending_with"] == []


def test_a_maker_who_declines_ends_the_refund(api, make_action):
    approval_id = api.held(make_action())

    declined = api.review(approval_id, "decline")
    too_late = api.decide(approval_id)

    assert declined.json()["approval"]["status"] == "rejected"
    assert declined.json()["approval"]["checker_id"] is None
    assert error(too_late) == (409, "already_settled")


def test_a_checker_may_reject_a_refund_the_maker_passed_on(api, make_action):
    approval_id = api.held(make_action())
    api.review(approval_id)

    rejected = api.decide(approval_id, "reject")

    assert rejected.json()["approval"]["status"] == "rejected"
    assert rejected.json()["approval"]["checker_decision"] == "reject"


def test_a_checker_decides_any_other_held_action_alone(api, make_action):
    approval_id = api.held(make_action(tool="update_address"))

    review = api.review(approval_id)
    decided = api.decide(approval_id)

    assert error(review) == (409, "wrong_step")
    assert decided.json()["approval"]["status"] == "approved"
    assert decided.json()["approval"]["maker_id"] is None


def test_a_checker_cannot_skip_the_makers_review_of_a_refund(api, make_action):
    approval_id = api.held(make_action())

    response = api.decide(approval_id)

    assert error(response) == (409, "wrong_step")
    assert "approval maker's review first" in response.json()["error"]["message"]


def test_nobody_takes_both_steps_on_one_refund(make_api, make_action, clock):
    api = make_api()
    both = "USRRAPP009"
    api.post(
        "/v1/staff",
        ADMIN,
        json={
            "staff_id": both,
            "display_name": "Alex Both",
            "roles": ["approval_maker", "approval_checker"],
            "password": "both-roles-password",
        },
    )
    token = api.sign_in(both, "both-roles-password").json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    approval_id = api.held(make_action())

    api.client.post(
        f"/v1/approvals/{approval_id}/review",
        json={"decision": "proceed", "comment": "Checked the order."},
        headers=headers,
    )
    own = api.client.post(
        f"/v1/approvals/{approval_id}/decision",
        json={"decision": "approve", "comment": "Approving my own review."},
        headers=headers,
    )
    detail = api.get(f"/v1/approvals/{approval_id}", ANALYST).json()

    assert error(own) == (403, "same_person")
    assert detail["pending_with"] == [CHECKER]
    assert both not in detail["pending_with"]


@pytest.mark.parametrize(
    ("who", "step"),
    [
        (CHECKER, "review"),
        (ANALYST, "review"),
        (ADMIN, "review"),
        (AUDITOR, "review"),
        (MAKER, "decide"),
        (ANALYST, "decide"),
        (ADMIN, "decide"),
        (AUDITOR, "decide"),
    ],
)
def test_each_step_needs_its_own_role(api, make_action, who, step):
    approval_id = api.held(
        make_action(tool="update_address" if step == "decide" else "issue_refund")
    )

    response = getattr(api, step)(approval_id, as_=who)

    assert error(response) == (403, "role_required")


def test_a_step_needs_a_written_reason(api, make_action):
    approval_id = api.held(make_action())

    response = api.post(
        f"/v1/approvals/{approval_id}/review",
        MAKER,
        json={"decision": "proceed", "comment": "  "},
    )

    assert error(response) == (422, "invalid_request")
    assert "comment" in response.json()["error"]["message"]


def test_a_request_nobody_decides_in_time_lapses(api, make_action, clock):
    approval_id = api.held(make_action())
    api.review(approval_id)
    clock.advance(minutes=60)

    late = api.decide(approval_id)
    detail = api.get(f"/v1/approvals/{approval_id}", ANALYST).json()

    assert error(late) == (409, "request_expired")
    assert detail["approval"]["status"] == "expired"
    assert detail["approval"]["maker_decision"] == "proceed"
    assert detail["pending_with"] == []


def test_a_step_on_an_unknown_request_is_not_found(api):
    assert error(api.review("APR-999999")) == (404, "not_found")
    assert error(api.get("/v1/approvals/APR-999999", ANALYST)) == (404, "not_found")


def test_staff_other_than_administrators_and_auditors_see_numbers_in_part(
    api, make_action
):
    approval_id = api.held(
        make_action(reason="Refund to ACC-00001234 needs a person's approval.")
    )

    for who in (MAKER, CHECKER, ANALYST):
        detail = api.get(f"/v1/approvals/{approval_id}", who).json()
        assert detail["masked"]
        assert detail["call"]["arguments"]["account_id"] == "ACC-****1234"
        assert (
            detail["call"]["arguments"]["original_transaction_id"] == "TXN-******0042"
        )
        assert detail["call"]["arguments"]["amount"] == "450.00"
        assert (
            detail["approval"]["reason"]
            == "Refund to ACC-****1234 needs a person's approval."
        )
    for who in (ADMIN, AUDITOR):
        full = api.get(f"/v1/approvals/{approval_id}", who).json()
        assert not full["masked"]
        assert full["call"]["arguments"]["account_id"] == "ACC-00001234"
        assert (
            full["approval"]["reason"]
            == "Refund to ACC-00001234 needs a person's approval."
        )


def test_a_request_shows_what_the_approver_needs_to_decide(api, make_action, clock):
    risk = {
        "correlation_id": "00000000-0000-4000-8000-000000000001",
        "model_version": "1.0.0",
        "feature_schema_version": "1.0.0",
        "risk_score": 0.55,
        "risk_band": "medium",
        "thresholds": {"review_threshold": 0.5, "block_threshold": 0.8},
        "top_features": ["log_amount"],
        "assessed_at": clock().isoformat(),
    }
    action = make_action(
        reason_codes=("HIGH_RISK",),
        risk=risk,
        correlation_id="00000000-0000-4000-8000-000000000001",
    )
    approval_id = api.held(action)

    detail = api.get(f"/v1/approvals/{approval_id}", CHECKER).json()

    assert detail["reason_codes"] == ["HIGH_RISK"]
    assert detail["risk"]["risk_score"] == 0.55
    assert detail["call"]["tool_name"] == "issue_refund"
    assert detail["call"]["customer_id"] == "CUS-000123"
    assert detail["call"]["agent_id"] == "AGT-001"
    assert detail["pending_role"] == "approval_maker"
    assert detail["pending_with"] == [MAKER]


def test_the_queue_lists_requests_by_status_and_kind(api, make_action, clock):
    refund = api.held(make_action())
    clock.advance(minutes=1)
    other = api.held(make_action(tool="update_address"))
    clock.advance(minutes=1)
    done = api.held(make_action())
    api.review(done, "decline")

    def ids(**params):
        response = api.get("/v1/approvals", ANALYST, params=params)
        assert response.status_code == 200, response.text
        return [item["approval"]["approval_id"] for item in response.json()]

    assert ids() == [done, other, refund]
    assert ids(order="oldest") == [refund, other, done]
    assert ids(status="pending_review") == [refund]
    assert ids(status=["pending_review", "pending_approval"]) == [other, refund]
    assert ids(kind="other") == [other]
    assert ids(limit=1) == [done]
    assert (
        api.get("/v1/approvals", ANALYST, params={"status": "waiting"}).status_code
        == 422
    )


def test_anyone_with_a_role_may_look_but_a_member_without_one_may_not(api, make_action):
    api.held(make_action())
    api.post(
        "/v1/staff",
        ADMIN,
        json={
            "staff_id": "USRNEW001",
            "display_name": "No Role Yet",
            "roles": ["analyst"],
            "password": "a-new-password-01",
        },
    )
    api.client.patch("/v1/staff/USRNEW001", json={"roles": []}, headers=api.auth(ADMIN))

    for who in (MAKER, CHECKER, ANALYST, ADMIN, AUDITOR):
        assert api.get("/v1/approvals", who).status_code == 200
    token = api.sign_in("USRNEW001", "a-new-password-01").json()["token"]
    response = api.client.get(
        "/v1/approvals", headers={"Authorization": f"Bearer {token}"}
    )
    assert error(response) == (403, "role_required")
    assert "no role yet" in response.json()["error"]["message"]


def report_rows(response):
    return list(csv.DictReader(io.StringIO(response.text)))


def test_analysts_administrators_and_auditors_download_every_request_with_its_times(
    api, make_action, clock
):
    first = api.held(make_action())
    api.review(first)
    api.decide(first)
    clock.advance(days=1)
    api.held(make_action(tool="update_address"))

    response = api.get("/v1/reports/approvals.csv", ANALYST)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert response.headers["content-disposition"] == (
        'attachment; filename="approvals-20270116-090000.csv"'
    )
    rows = report_rows(response)
    assert [row["approval_id"] for row in rows] == [first, "APR-000002"]
    assert rows[0]["status"] == "approved"
    assert rows[0]["account_id"] == "ACC-****1234"
    assert rows[0]["transaction_id"] == "TXN-******0042"
    assert rows[0]["amount"] == "450.00"
    assert rows[0]["created_at"] == "2027-01-15T09:00:00Z"
    assert rows[0]["maker_id"] == MAKER
    assert rows[0]["checker_id"] == CHECKER
    assert rows[1]["pending_with"] == CHECKER
    assert rows[1]["account_id"] == ""
    for who in (ADMIN, AUDITOR):
        full = report_rows(api.get("/v1/reports/approvals.csv", who))
        assert full[0]["account_id"] == "ACC-00001234"


def test_the_report_can_be_narrowed_to_days_status_and_kind(api, make_action, clock):
    api.held(make_action())
    clock.advance(days=1)
    api.held(make_action(tool="update_address"))
    clock.advance(days=1)
    api.held(make_action())

    def ids(**params):
        response = api.get("/v1/reports/approvals.csv", ANALYST, params=params)
        assert response.status_code == 200, response.text
        return [row["approval_id"] for row in report_rows(response)]

    assert ids(created_from="2027-01-16") == ["APR-000002", "APR-000003"]
    assert ids(created_to="2027-01-16") == ["APR-000001", "APR-000002"]
    assert ids(created_from="2027-01-16", created_to="2027-01-16") == ["APR-000002"]
    assert ids(kind="refund") == ["APR-000001", "APR-000003"]
    assert ids(status="expired") == ["APR-000001", "APR-000002"]
    assert ids(status="pending_review") == ["APR-000003"]
    backwards = api.get(
        "/v1/reports/approvals.csv",
        ANALYST,
        params={"created_from": "2027-01-17", "created_to": "2027-01-16"},
    )
    assert error(backwards) == (422, "invalid_request")


def test_makers_and_checkers_cannot_download_the_report(api):
    for who in (MAKER, CHECKER):
        assert error(api.get("/v1/reports/approvals.csv", who)) == (
            403,
            "role_required",
        )


def test_text_a_spreadsheet_would_run_as_a_formula_is_neutralised(api, make_action):
    approval_id = api.held(make_action())
    api.post(
        f"/v1/approvals/{approval_id}/review",
        MAKER,
        json={"decision": "decline", "comment": '=HYPERLINK("http://x")'},
    )

    [row] = report_rows(api.get("/v1/reports/approvals.csv", ANALYST))

    assert row["maker_comment"] == '\'=HYPERLINK("http://x")'


class Racing(MemoryStore):
    """A store where another member of staff acts just before each saved step."""

    def __init__(self, competing_status):
        super().__init__()
        self.competing_status = competing_status

    def record_step(self, approval, *, expected):
        held = self.get_request(approval.approval_id)
        if self.competing_status is not None:
            competing = approval.model_copy(
                update={"status": ApprovalStatus(self.competing_status)}
            )
            super().record_step(competing, expected=expected)
        else:
            self._requests[approval.approval_id] = held
        return False


@pytest.mark.parametrize(
    ("competing_status", "code"),
    [("rejected", "already_settled"), (None, "conflict")],
)
def test_two_people_acting_at_once_cannot_both_succeed(
    make_api, make_action, seed_staff, competing_status, code
):
    store = Racing(competing_status)
    seed_staff(store)
    api = make_api(store=store)
    approval_id = api.held(make_action())

    response = api.review(approval_id, "decline")

    assert error(response) == (409, code)


def test_the_whole_flow_runs_on_postgresql(migrated, make_api, make_action, seed_staff):
    seeding = PostgresStore.connect(migrated.service_url, wait=True)
    seed_staff(seeding)
    seeding.close()
    api = make_api(own_store=True, database_url=migrated.service_url_form)

    with api.client:
        ready = api.client.get("/readyz").json()
        approval_id = api.held(make_action())
        api.review(approval_id)
        decided = api.decide(approval_id)
        report = report_rows(api.get("/v1/reports/approvals.csv", ANALYST))

    assert ready == {"status": "ready", "store": "postgres"}
    assert decided.json()["approval"]["status"] == "approved"
    assert [row["status"] for row in report] == ["approved"]
