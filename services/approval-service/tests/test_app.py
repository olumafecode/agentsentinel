"""Health, readiness, errors and the documented interface."""

from dataclasses import replace

from fastapi.testclient import TestClient

from approval_service.errors import StoreUnavailable
from approval_service.main import MAX_BODY_BYTES, SERVICE_KEY_HEADER, create_app
from approval_service.staff import seed
from approval_service.store import MemoryStore

SERVICE_KEY = "service-key-for-tests-only-0123456789"


def test_the_service_is_live_and_ready_once_it_has_an_administrator(
    api, make_api, empty_store
):
    assert api.client.get("/healthz").json() == {"status": "ok"}
    assert api.client.get("/readyz").json() == {"status": "ready", "store": "memory"}

    empty = make_api(store=empty_store).client.get("/readyz")
    assert empty.status_code == 503
    assert empty.json()["status"] == "not_ready"


def test_without_a_database_it_runs_in_memory_with_the_seeded_staff(settings):
    client = TestClient(create_app(settings))

    assert client.get("/readyz").json() == {"status": "ready", "store": "memory"}
    signed_in = client.post(
        "/v1/staff/sign-in",
        json={"staff_id": "USRASA001", "password": "admin-password-0001"},
    )
    assert signed_in.status_code == 200


def test_in_memory_only_the_staff_with_a_password_are_created(settings):
    partial = replace(settings, staff_passwords={"USRRAPP001": "maker-password-01"})
    client = TestClient(create_app(partial))

    assert client.get("/readyz").status_code == 503
    assert (
        client.post(
            "/v1/staff/sign-in",
            json={"staff_id": "USRRAPP001", "password": "maker-password-01"},
        ).status_code
        == 200
    )


def held(client, content, headers=None):
    return client.post(
        "/v1/held",
        content=content,
        headers={SERVICE_KEY_HEADER: SERVICE_KEY, **(headers or {})},
    )


def test_a_body_that_is_not_json_is_refused_with_400(api):
    response = held(api.client, b"{not json", {"Content-Type": "application/json"})

    assert response.status_code == 400
    assert response.json() == {
        "error": {"code": "invalid_json", "message": "the request body must be JSON"}
    }


def test_a_body_larger_than_64_kb_is_refused_before_it_is_read(api):
    big = b"x" * (MAX_BODY_BYTES + 1)

    declared = held(api.client, big)
    streamed = held(api.client, iter([big[:40_000], big[40_000:]]))

    for response in (declared, streamed):
        assert response.status_code == 413
        assert response.json()["error"]["code"] == "body_too_large"


def test_a_body_that_breaks_the_contract_names_what_is_wrong(api, make_action):
    body = make_action().model_dump(mode="json")
    body["reason_codes"] = []
    body["request"]["agent_id"] = "VERA"

    response = api.gateway("POST", "/v1/held", json=body)

    assert response.status_code == 422
    message = response.json()["error"]["message"]
    assert "request.agent_id" in message
    assert "reason_codes" in message


def test_unknown_paths_and_methods_answer_in_the_same_form(api):
    missing = api.client.get("/v1/nothing")
    wrong_method = api.client.delete("/v1/held")

    assert (missing.status_code, missing.json()["error"]["code"]) == (404, "not_found")
    assert (wrong_method.status_code, wrong_method.json()["error"]["code"]) == (
        405,
        "method_not_allowed",
    )


def test_a_database_that_stops_answering_gives_503(make_api, make_action, clock):
    class Broken(MemoryStore):
        def add_request(self, *args, **kwargs):
            raise StoreUnavailable("the approval store is not available")

    store = Broken()
    seed(store, {"USRASA001": "admin-password-0001"}, now=clock(), require_all=False)
    api = make_api(store=store)

    response = api.hold(make_action())

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "store_unavailable"


def test_the_interface_documents_both_ways_of_signing_calls(api):
    document = api.client.get("/openapi.json").json()

    schemes = document["components"]["securitySchemes"]
    assert schemes["ServiceKey"] == {
        "type": "apiKey",
        "in": "header",
        "name": SERVICE_KEY_HEADER,
        "description": "APPROVAL_SERVICE_KEY, shared with the gateway",
    }
    assert schemes["StaffToken"]["scheme"] == "bearer"
    paths = document["paths"]
    assert {"ServiceKey": []} in paths["/v1/held"]["post"]["security"]
    assert {"StaffToken": []} in paths["/v1/approvals"]["get"]["security"]
    assert "security" not in paths["/v1/staff/sign-in"]["post"]
    assert "HeldAction" in document["components"]["schemas"]


def test_signing_in_needs_no_token(api):
    response = api.client.post(
        "/v1/staff/sign-in", json={"staff_id": "USRASA001", "password": "x"}
    )

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "sign_in_failed"
