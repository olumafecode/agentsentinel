"""The approval service client's handling of answers the dashboard cannot use."""

import httpx2
import pytest

from dashboard.staff_api import ApiError, ApiUnavailable, StaffApi


def api(handler):
    return StaffApi(
        "http://approval-service:8004/",
        client=httpx2.Client(transport=httpx2.MockTransport(handler)),
    )


def test_every_call_carries_the_token_and_filters():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx2.Response(200, json=[])

    assert api(handler).approvals("st1.x", statuses=("approved",), kind="refund") == []
    request = seen[0]
    assert request.url.path == "/v1/approvals"
    assert request.headers["authorization"] == "Bearer st1.x"
    assert request.url.params.get_list("status") == ["approved"]
    assert request.url.params["kind"] == "refund"
    assert request.url.params["order"] == "newest"


def test_a_refusal_carries_the_services_words():
    def handler(_):
        return httpx2.Response(
            409, json={"error": {"code": "wrong_step", "message": "not yet"}}
        )

    with pytest.raises(ApiError) as caught:
        api(handler).me("st1.x")
    assert (caught.value.status_code, caught.value.code, caught.value.message) == (
        409,
        "wrong_step",
        "not yet",
    )


def test_a_refusal_without_a_body_is_still_a_refusal():
    with pytest.raises(ApiError) as caught:
        api(lambda _: httpx2.Response(403, text="Forbidden")).me("st1.x")
    assert caught.value.code == "refused"
    assert caught.value.message == "the approval service refused the request"


@pytest.mark.parametrize(
    "response",
    [
        httpx2.Response(500, json={"error": {"code": "internal", "message": "x"}}),
        httpx2.Response(200, json={"staff_id": "not a member"}),
        httpx2.Response(200, text="<html>a proxy page</html>"),
    ],
)
def test_an_unusable_answer_means_the_service_is_unavailable(response):
    with pytest.raises(ApiUnavailable):
        api(lambda _: response).me("st1.x")


def test_an_unreachable_service_is_unavailable_and_not_ready():
    def handler(request):
        raise httpx2.ConnectError("refused", request=request)

    client = api(handler)
    with pytest.raises(ApiUnavailable, match="could not be reached"):
        client.me("st1.x")
    assert client.ready() is False


def test_the_client_it_was_given_stays_open():
    client = httpx2.Client(
        transport=httpx2.MockTransport(lambda _: httpx2.Response(200, json={}))
    )
    StaffApi("http://approval-service:8004", client=client).close()
    assert not client.is_closed
    owned = StaffApi("http://approval-service:8004")
    owned.close()
