"""Only created staff sign in; administrators manage staff and the lapse time, auditors
read the staff list and the log and set the lapse time, and every change is logged."""

import pytest

from approval_service.staff import SEED_STAFF

MAKER, CHECKER, ANALYST, ADMIN, AUDITOR = (person.staff_id for person in SEED_STAFF)


def error(response):
    return response.status_code, response.json()["error"]["code"]


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def test_a_member_of_staff_signs_in_with_their_staff_id_and_password(api, clock):
    response = api.sign_in(MAKER)

    assert response.status_code == 200
    body = response.json()
    assert body["token"].startswith("st1.")
    assert body["staff"]["staff_id"] == MAKER
    assert body["staff"]["display_name"] == "Morgan Hale"
    assert body["staff"]["roles"] == ["approval_maker"]
    assert body["staff"]["last_sign_in_at"].startswith("2027-01-15T09:00")
    assert body["expires_at"].startswith("2027-01-15T17:00")
    assert "password" not in str(body)
    me = api.client.get("/v1/staff/me", headers=bearer(body["token"]))
    assert me.json()["staff_id"] == MAKER


def test_the_staff_id_may_be_typed_in_lower_case(api):
    assert api.sign_in(MAKER.lower(), "maker-password-01").status_code == 200


@pytest.mark.parametrize(
    ("staff_id", "password"),
    [(MAKER, "not-the-password"), ("USRNOBODY001", "maker-password-01"), ("", "x")],
)
def test_a_wrong_staff_id_or_password_gets_the_same_answer(api, staff_id, password):
    response = api.sign_in(staff_id, password)

    if staff_id:
        assert error(response) == (401, "sign_in_failed")
        assert response.json()["error"]["message"] == (
            "the staff ID or the password is wrong"
        )
    else:
        assert error(response) == (422, "invalid_request")


def test_five_wrong_passwords_lock_the_account_for_fifteen_minutes(api, clock):
    answers = [error(api.sign_in(ANALYST, "wrong-password")) for _ in range(5)]
    while_locked = api.sign_in(ANALYST)

    assert answers == [(401, "sign_in_failed")] * 4 + [(429, "account_locked")]
    assert error(while_locked) == (429, "account_locked")
    assert while_locked.headers["Retry-After"] == "900"
    clock.advance(minutes=14)
    assert api.sign_in(ANALYST).status_code == 429
    clock.advance(minutes=1)
    assert api.sign_in(ANALYST).status_code == 200


def test_a_right_password_starts_the_count_of_wrong_ones_again(api):
    for _ in range(4):
        api.sign_in(ANALYST, "wrong-password")
    assert api.sign_in(ANALYST).status_code == 200

    answers = [error(api.sign_in(ANALYST, "wrong-password")) for _ in range(4)]

    assert answers == [(401, "sign_in_failed")] * 4


@pytest.mark.parametrize(
    ("headers", "code"),
    [
        ({}, "missing_staff_token"),
        ({"Authorization": "Basic dXNlcjpwYXNz"}, "missing_staff_token"),
        (bearer("st1.not-a-token"), "staff_token_malformed"),
        (bearer("s1.e30.e30"), "staff_token_version_unsupported"),
    ],
)
def test_staff_endpoints_need_a_valid_token(api, headers, code):
    response = api.client.get("/v1/approvals", headers=headers)

    assert error(response) == (401, code)
    assert response.headers["WWW-Authenticate"] == "Bearer"


def test_a_token_lasts_eight_hours(api, clock):
    token = api.sign_in(MAKER).json()["token"]
    clock.advance(hours=8)

    response = api.client.get("/v1/staff/me", headers=bearer(token))

    assert error(response) == (401, "staff_token_expired")


def test_signing_out_ends_every_token_issued_until_then(api, clock):
    first = api.sign_in(MAKER).json()["token"]
    second = api.sign_in(MAKER).json()["token"]

    signed_out = api.client.post("/v1/staff/sign-out", headers=bearer(first))
    clock.advance(seconds=1)
    fresh = api.sign_in(MAKER).json()["token"]

    assert signed_out.status_code == 204
    assert error(api.client.get("/v1/staff/me", headers=bearer(second))) == (
        401,
        "staff_token_revoked",
    )
    assert api.client.get("/v1/staff/me", headers=bearer(fresh)).status_code == 200


def new_staff(**changes):
    return {
        "staff_id": "USRRAPP003",
        "display_name": "Sam Ortiz",
        "roles": ["approval_maker"],
        "password": "sam-first-password",
    } | changes


def test_an_administrator_creates_staff_who_can_then_sign_in(api, clock):
    created = api.post("/v1/staff", ADMIN, json=new_staff())
    again = api.post("/v1/staff", ADMIN, json=new_staff(display_name="Someone Else"))

    assert created.status_code == 201
    assert created.json() == {
        "staff_id": "USRRAPP003",
        "display_name": "Sam Ortiz",
        "roles": ["approval_maker"],
        "active": True,
        "created_at": "2027-01-15T09:00:00Z",
        "last_sign_in_at": None,
    }
    assert error(again) == (409, "staff_exists")
    assert api.sign_in("USRRAPP003", "sam-first-password").status_code == 200
    listed = api.get("/v1/staff", ADMIN).json()
    assert [member["staff_id"] for member in listed] == sorted(
        [MAKER, CHECKER, ANALYST, ADMIN, AUDITOR, "USRRAPP003"]
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"staff_id": "sam"},
        {"password": "too-short"},
        {"roles": []},
        {"roles": ["approval_maker", "approval_maker"]},
        {"roles": ["superuser"]},
        {"display_name": "S"},
    ],
)
def test_a_new_member_of_staff_must_be_well_formed(api, changes):
    assert error(api.post("/v1/staff", ADMIN, json=new_staff(**changes))) == (
        422,
        "invalid_request",
    )


def test_only_an_administrator_manages_staff(api):
    for who in (MAKER, CHECKER, ANALYST):
        assert error(api.get("/v1/staff", who)) == (403, "role_required")
        assert error(api.post("/v1/staff", who, json=new_staff())) == (
            403,
            "role_required",
        )
        response = api.client.patch(
            f"/v1/staff/{MAKER}", json={"active": False}, headers=api.auth(who)
        )
        assert error(response) == (403, "role_required")
        assert error(api.get("/v1/admin-changes", who)) == (403, "role_required")


def test_an_auditor_reads_the_staff_list_and_the_log_but_changes_no_one(api):
    api.post("/v1/staff", ADMIN, json=new_staff())
    api.auth(AUDITOR)
    before = api.get("/v1/staff", ADMIN).json()
    attempts = [
        api.post("/v1/staff", AUDITOR, json=new_staff(staff_id="USRRAPP004")),
        api.client.patch(
            f"/v1/staff/{MAKER}",
            json={"roles": ["approval_checker"]},
            headers=api.auth(AUDITOR),
        ),
        api.client.patch(
            f"/v1/staff/{MAKER}", json={"active": False}, headers=api.auth(AUDITOR)
        ),
        api.client.patch(
            "/v1/staff/USRRAPP003", json={"active": True}, headers=api.auth(AUDITOR)
        ),
        api.client.patch(
            f"/v1/staff/{AUDITOR}",
            json={"roles": ["auditor", "administrator"]},
            headers=api.auth(AUDITOR),
        ),
    ]

    listed = api.get("/v1/staff", AUDITOR)
    logged = api.get("/v1/admin-changes", AUDITOR)

    for refused in attempts:
        assert error(refused) == (403, "role_required")
        assert refused.json()["error"]["message"] == "this needs the administrator role"
    assert listed.status_code == 200
    assert listed.json() == before
    assert [c["action"] for c in logged.json()] == ["created_staff"]
    assert api.get("/v1/staff/me", AUDITOR).json()["roles"] == ["auditor"]


def test_a_role_change_takes_effect_at_once(api, make_action):
    approval_id = api.held(make_action(tool="update_address"))
    headers = api.auth(ANALYST)
    assert error(api.decide(approval_id, as_=ANALYST)) == (403, "role_required")

    changed = api.client.patch(
        f"/v1/staff/{ANALYST}",
        json={"roles": ["analyst", "approval_checker"]},
        headers=api.auth(ADMIN),
    )
    decided = api.client.post(
        f"/v1/approvals/{approval_id}/decision",
        json={"decision": "approve", "comment": "Address confirmed by phone."},
        headers=headers,
    )

    assert changed.json()["roles"] == ["analyst", "approval_checker"]
    assert decided.status_code == 200


def test_a_disabled_account_is_signed_out_and_cannot_sign_in_until_enabled(api, clock):
    token = api.sign_in(MAKER).json()["token"]

    disabled = api.client.patch(
        f"/v1/staff/{MAKER}", json={"active": False}, headers=api.auth(ADMIN)
    )
    refused = api.sign_in(MAKER)
    stale = api.client.get("/v1/staff/me", headers=bearer(token))
    clock.advance(seconds=1)
    api.client.patch(
        f"/v1/staff/{MAKER}", json={"active": True}, headers=api.auth(ADMIN)
    )

    assert disabled.json()["active"] is False
    assert error(refused) == (403, "account_disabled")
    assert error(stale) == (401, "staff_token_revoked")
    assert error(api.client.get("/v1/staff/me", headers=bearer(token))) == (
        401,
        "staff_token_revoked",
    )
    assert api.sign_in(MAKER).status_code == 200


def test_an_administrator_cannot_change_their_own_account(api):
    response = api.client.patch(
        f"/v1/staff/{ADMIN}", json={"active": False}, headers=api.auth(ADMIN)
    )

    assert error(response) == (403, "own_account")


def test_a_change_must_change_something_and_name_someone_who_exists(api):
    empty = api.client.patch(f"/v1/staff/{MAKER}", json={}, headers=api.auth(ADMIN))
    nobody = api.client.patch(
        "/v1/staff/USRNOBODY001", json={"active": False}, headers=api.auth(ADMIN)
    )

    assert error(empty) == (422, "invalid_request")
    assert error(nobody) == (404, "not_found")


def test_every_administrators_change_is_logged_newest_first(api, clock):
    api.post("/v1/staff", ADMIN, json=new_staff())
    clock.advance(minutes=1)
    api.client.patch(
        "/v1/staff/USRRAPP003",
        json={"roles": ["approval_checker"], "active": False},
        headers=api.auth(ADMIN),
    )
    clock.advance(minutes=1)
    api.client.patch(
        "/v1/staff/USRRAPP003", json={"active": False}, headers=api.auth(ADMIN)
    )
    api.client.put("/v1/settings", json={"lapse_minutes": 30}, headers=api.auth(ADMIN))

    changes = api.get("/v1/admin-changes", ADMIN).json()

    assert [(c["action"], c["subject"]) for c in changes] == [
        ("set_lapse", "lapse_minutes"),
        ("disabled_staff", "USRRAPP003"),
        ("changed_roles", "USRRAPP003"),
        ("created_staff", "USRRAPP003"),
    ]
    assert all(c["changed_by"] == ADMIN for c in changes)
    assert changes[0]["detail"] == "Changed the lapse time from 60 to 30 minutes."
    assert changes[2]["detail"] == (
        "Changed the roles of USRRAPP003 from approval maker to approval checker."
    )
    assert changes[3]["detail"] == (
        "Created USRRAPP003 (Sam Ortiz) with the roles: approval maker."
    )
    assert changes[3]["changed_at"] == "2027-01-15T09:00:00Z"
    assert len(api.get("/v1/admin-changes", ADMIN, params={"limit": 1}).json()) == 1


def test_the_lapse_time_starts_from_the_setting_and_an_administrator_changes_it(
    api, clock
):
    default = api.get("/v1/settings", ANALYST).json()
    refused = api.client.put(
        "/v1/settings", json={"lapse_minutes": 5}, headers=api.auth(CHECKER)
    )
    clock.advance(minutes=1)
    changed = api.client.put(
        "/v1/settings", json={"lapse_minutes": 5}, headers=api.auth(ADMIN)
    )

    assert default == {"lapse_minutes": 60, "updated_by": None, "updated_at": None}
    assert error(refused) == (403, "role_required")
    assert changed.json() == {
        "lapse_minutes": 5,
        "updated_by": ADMIN,
        "updated_at": "2027-01-15T09:01:00Z",
    }
    assert api.get("/v1/settings", MAKER).json()["lapse_minutes"] == 5


def test_an_auditor_sets_the_lapse_time_and_the_log_names_them(api, clock, make_action):
    clock.advance(minutes=5)
    changed = api.client.put(
        "/v1/settings", json={"lapse_minutes": 15}, headers=api.auth(AUDITOR)
    )
    approval_id = api.held(make_action(held_at=clock()))

    held = api.get(f"/v1/approvals/{approval_id}", MAKER).json()["approval"]
    logged = api.get("/v1/admin-changes", ADMIN).json()

    assert changed.json() == {
        "lapse_minutes": 15,
        "updated_by": AUDITOR,
        "updated_at": "2027-01-15T09:05:00Z",
    }
    assert held["expires_at"] == "2027-01-15T09:20:00Z"
    assert [(c["action"], c["changed_by"], c["detail"]) for c in logged] == [
        ("set_lapse", AUDITOR, "Changed the lapse time from 60 to 15 minutes.")
    ]


@pytest.mark.parametrize("minutes", [0, 1441, "an hour"])
def test_the_lapse_time_stays_between_a_minute_and_a_day(api, minutes):
    response = api.client.put(
        "/v1/settings", json={"lapse_minutes": minutes}, headers=api.auth(ADMIN)
    )

    assert error(response) == (422, "invalid_request")


def test_the_last_sign_in_time_is_recorded(api, clock):
    api.sign_in(CHECKER)
    clock.advance(hours=2)
    api.sign_in(CHECKER)

    [checker] = [
        m for m in api.get("/v1/staff", ADMIN).json() if m["staff_id"] == CHECKER
    ]

    assert checker["last_sign_in_at"] == "2027-01-15T11:00:00Z"
