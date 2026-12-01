"""The gateway holds actions, collects settled ones and reports what it did with them."""

from datetime import timedelta

import pytest

from approval_service.main import SERVICE_KEY_HEADER


def test_holding_an_action_opens_a_request_that_lapses_after_the_set_time(
    api, make_action, clock
):
    response = api.hold(make_action())

    assert response.status_code == 201
    assert response.json() == {
        "approval_id": "APR-000001",
        "status": "pending_review",
        "expires_at": (clock() + timedelta(minutes=60))
        .isoformat()
        .replace("+00:00", "Z"),
    }


def test_a_held_action_other_than_a_refund_goes_straight_to_a_checker(api, make_action):
    response = api.hold(make_action(tool="update_address"))

    assert response.json()["status"] == "pending_approval"


def test_holding_the_same_action_again_returns_the_same_ticket(api, make_action, clock):
    action = make_action()
    first = api.hold(action)
    clock.advance(minutes=2)

    again = api.hold(action)

    assert again.status_code == 200
    assert again.json() == first.json()


def test_another_action_under_a_used_correlation_id_is_refused(api, make_action):
    action = make_action()
    api.held(action)
    changed = action.request.model_copy(
        update={"arguments": {**action.request.arguments, "amount": "4500.00"}}
    )

    response = api.hold(action.model_copy(update={"request": changed}))

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "correlation_conflict"


@pytest.mark.parametrize(
    ("headers", "code"),
    [
        ({}, "missing_service_key"),
        ({SERVICE_KEY_HEADER: "not-the-key"}, "invalid_service_key"),
    ],
)
def test_only_the_gateway_with_the_service_key_may_call(
    api, make_action, headers, code
):
    for method, path, body in (
        ("POST", "/v1/held", make_action().model_dump(mode="json")),
        ("GET", "/v1/held/settled", None),
        ("POST", "/v1/held/APR-000001/closure", {}),
    ):
        response = api.client.request(method, path, json=body, headers=headers)

        assert response.status_code == 401, path
        assert response.json()["error"]["code"] == code


def test_a_staff_token_is_not_a_service_key(api, make_action):
    response = api.client.post(
        "/v1/held",
        json=make_action().model_dump(mode="json"),
        headers=api.auth("USRASA001"),
    )

    assert response.json()["error"]["code"] == "missing_service_key"


def test_settled_requests_come_with_the_call_they_hold_until_closed(api, make_action):
    action = make_action()
    approval_id = api.held(action)
    api.held(make_action())
    api.review(approval_id)
    api.decide(approval_id)

    settled = api.gateway("GET", "/v1/held/settled").json()

    assert [item["approval"]["approval_id"] for item in settled] == [approval_id]
    assert settled[0]["approval"]["status"] == "approved"
    assert settled[0]["request"] == action.request.model_dump(mode="json")
    assert settled[0]["reason_codes"] == ["REFUND_OVER_LIMIT"]


def test_a_lapsed_request_is_handed_back_as_expired(api, make_action, clock):
    approval_id = api.held(make_action())
    clock.advance(minutes=60)

    [settled] = api.gateway("GET", "/v1/held/settled").json()

    assert settled["approval"]["approval_id"] == approval_id
    assert settled["approval"]["status"] == "expired"


def closure(clock, outcome="executed", codes=("APPROVED_BY_HUMAN",)):
    return {
        "outcome": outcome,
        "reason_codes": list(codes),
        "closed_at": clock().isoformat(),
    }


def test_closing_records_the_outcome_once_and_a_repeat_is_harmless(
    api, make_action, clock
):
    approval_id = api.held(make_action())
    api.review(approval_id)
    api.decide(approval_id)

    first = api.gateway("POST", f"/v1/held/{approval_id}/closure", json=closure(clock))
    again = api.gateway("POST", f"/v1/held/{approval_id}/closure", json=closure(clock))
    other = api.gateway(
        "POST",
        f"/v1/held/{approval_id}/closure",
        json=closure(clock, "stopped", ["OUTSIDE_CUSTOMER_SCOPE"]),
    )

    assert first.status_code == again.status_code == 200
    assert first.json()["outcome"] == "executed"
    assert again.json() == first.json()
    assert other.status_code == 409
    assert other.json()["error"]["code"] == "already_closed"
    assert api.gateway("GET", "/v1/held/settled").json() == []
    detail = api.get(f"/v1/approvals/{approval_id}", "USRRAV001").json()
    assert detail["outcome_reason_codes"] == ["APPROVED_BY_HUMAN"]


def test_a_request_is_closed_only_once_settled_and_executed_only_if_approved(
    api, make_action, clock
):
    open_id = api.held(make_action())
    declined_id = api.held(make_action())
    api.review(declined_id, "decline")

    still_open = api.gateway("POST", f"/v1/held/{open_id}/closure", json=closure(clock))
    declined = api.gateway(
        "POST", f"/v1/held/{declined_id}/closure", json=closure(clock)
    )
    stopped = api.gateway(
        "POST",
        f"/v1/held/{declined_id}/closure",
        json=closure(clock, "stopped", ["REJECTED_BY_HUMAN"]),
    )
    missing = api.gateway("POST", "/v1/held/APR-999999/closure", json=closure(clock))

    assert (still_open.status_code, still_open.json()["error"]["code"]) == (
        409,
        "not_settled",
    )
    assert (declined.status_code, declined.json()["error"]["code"]) == (
        409,
        "not_approved",
    )
    assert stopped.status_code == 200
    assert stopped.json()["outcome"] == "stopped"
    assert missing.status_code == 404


def test_a_closure_dated_before_the_request_is_refused(api, make_action, clock):
    approval_id = api.held(make_action())
    api.review(approval_id, "decline")
    early = {
        **closure(clock, "stopped"),
        "closed_at": (clock() - timedelta(days=1)).isoformat(),
    }

    response = api.gateway("POST", f"/v1/held/{approval_id}/closure", json=early)

    assert response.status_code == 422


def test_held_actions_take_the_lapse_time_in_force_when_they_are_held(
    api, make_action, clock
):
    before = api.hold(make_action()).json()
    api.client.put(
        "/v1/settings", json={"lapse_minutes": 5}, headers=api.auth("USRASA001")
    )
    after = api.hold(make_action()).json()

    assert before["expires_at"].startswith("2027-01-15T10:00")
    assert after["expires_at"].startswith("2027-01-15T09:05")
