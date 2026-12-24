"""The overview's service health panel: asking each service whether it is ready
(US-22.3)."""

import threading
import time

import httpx2

from dashboard.config import HEALTH_SETTINGS
from dashboard.health import SERVICES, SETTINGS, Health, ServiceHealth, trail_tile

URLS = {
    "GATEWAY_URL": "http://gateway.test",
    "OPA_URL": "http://opa.test/",
    "RISK_ENGINE_URL": "http://risk-engine.test",
    "RAG_SERVICE_URL": "http://rag-service.test",
    "APPROVAL_SERVICE_URL": "http://approval-service.test",
    "BANK_URL": "http://bank.test",
}


def checker(answer, urls=URLS, timeout_seconds=1.0):
    client = httpx2.Client(transport=httpx2.MockTransport(answer))
    return ServiceHealth(urls, timeout_seconds=timeout_seconds, client=client)


def ready(_request):
    return httpx2.Response(200, json={"status": "ready"})


def by_name(tiles):
    return {tile.name: tile for tile in tiles}


def test_the_panel_checks_the_approval_service_and_every_other_setting():
    assert set(SETTINGS) == {*HEALTH_SETTINGS, "APPROVAL_SERVICE_URL"}


def test_each_service_is_asked_at_its_readiness_path_in_order():
    asked = []

    def answer(request):
        asked.append(str(request.url))
        return ready(request)

    tiles = checker(answer).check()

    assert [tile.name for tile in tiles] == [service.name for service in SERVICES]
    assert {tile.health for tile in tiles} == {Health.READY}
    assert all(tile.seconds is not None and tile.detail is None for tile in tiles)
    assert sorted(asked) == sorted(
        [
            "http://gateway.test/readyz",
            "http://opa.test/health?bundles=true",
            "http://risk-engine.test/readyz",
            "http://rag-service.test/readyz",
            "http://approval-service.test/readyz",
            "http://bank.test/readyz",
        ]
    )


def test_every_service_is_asked_at_once():
    started = threading.Barrier(len(SERVICES), timeout=2)

    def answer(request):
        started.wait()
        return ready(request)

    began = time.monotonic()
    tiles = checker(answer).check()

    assert {tile.health for tile in tiles} == {Health.READY}
    assert time.monotonic() - began < 2


def test_a_service_that_answers_503_is_not_ready():
    def answer(request):
        if request.url.host == "risk-engine.test":
            return httpx2.Response(503, json={"status": "not_ready"})
        return ready(request)

    risk = by_name(checker(answer).check())["Risk engine"]

    assert risk.health is Health.NOT_READY
    assert risk.detail == "It answered HTTP 503."


def test_the_gateway_says_what_it_cannot_reach():
    def answer(request):
        if request.url.host == "gateway.test":
            return httpx2.Response(
                503,
                json={
                    "status": "not_ready",
                    "audit": "unavailable",
                    "policy": "unavailable",
                    "risk": "ready",
                    "explanations": "ready",
                    "approvals": "ready",
                },
            )
        return ready(request)

    gateway = by_name(checker(answer).check())["Gateway"]

    assert gateway.health is Health.NOT_READY
    assert gateway.detail == "It cannot reach the audit trail or the bank policy."


def test_a_gateway_that_cannot_use_its_record_of_decisions_says_so():
    def answer(request):
        if request.url.host == "gateway.test":
            return httpx2.Response(
                503,
                json={
                    "status": "not_ready",
                    "audit": "ready",
                    "decisions": "unavailable",
                },
            )
        return ready(request)

    gateway = by_name(checker(answer).check())["Gateway"]

    assert gateway.health is Health.NOT_READY
    assert gateway.detail == "It cannot reach its record of decisions."


def test_a_ready_gateway_still_says_which_helper_is_down():
    def answer(request):
        if request.url.host == "gateway.test":
            return httpx2.Response(
                200, json={"status": "ready", "risk": "unavailable", "audit": "ready"}
            )
        return ready(request)

    gateway = by_name(checker(answer).check())["Gateway"]

    assert gateway.health is Health.READY
    assert gateway.detail == "It cannot reach the risk engine."


def test_a_service_that_does_not_answer_in_time_may_be_waking_up():
    def answer(request):
        if request.url.host == "rag-service.test":
            raise httpx2.ReadTimeout("asleep", request=request)
        return ready(request)

    explanations = by_name(checker(answer).check())["Explanation service"]

    assert explanations.health is Health.NO_ANSWER
    assert "may be waking up" in explanations.detail
    assert "press Refresh in a minute" in explanations.detail
    assert explanations.seconds is None


def test_a_service_that_cannot_be_reached_says_so():
    def answer(request):
        if request.url.host == "bank.test":
            raise httpx2.ConnectError("refused", request=request)
        return ready(request)

    bank = by_name(checker(answer).check())["Demo bank"]

    assert bank.health is Health.UNREACHABLE
    assert bank.detail == "It could not be reached."


def test_a_service_without_an_address_is_not_set_up():
    urls = {name: url for name, url in URLS.items() if name != "OPA_URL"}

    policy = by_name(checker(ready, urls=urls).check())["Bank policy (OPA)"]

    assert policy.health is Health.NOT_SET_UP
    assert policy.detail == "Set OPA_URL for the dashboard to check it."


def test_an_answer_that_is_not_json_is_still_read_by_its_status():
    def answer(request):
        if request.url.host == "gateway.test":
            return httpx2.Response(502, text="Bad gateway")
        return ready(request)

    gateway = by_name(checker(answer).check())["Gateway"]

    assert gateway.health is Health.NOT_READY
    assert gateway.detail == "It answered HTTP 502."


class Trail:
    def __init__(self, ready):
        self._ready = ready

    def ready(self):
        return self._ready


def test_the_audit_trail_is_asked_with_the_services():
    asked = threading.Barrier(len(SERVICES) + 1, timeout=2)

    class Together:
        def ready(self):
            return asked.wait() >= 0

    def answer(request):
        asked.wait()
        return ready(request)

    tiles = checker(answer).check_all(Together())

    assert [tile.name for tile in tiles] == [
        *(service.name for service in SERVICES),
        "Audit trail (PostgreSQL)",
    ]
    assert {tile.health for tile in tiles} == {Health.READY}


def test_the_audit_trail_is_checked_through_the_dashboards_own_reader():
    assert trail_tile(Trail(True)).health is Health.READY
    down = trail_tile(Trail(False))
    assert (down.health, down.detail) == (Health.NOT_READY, "It could not be read.")
    missing = trail_tile(None)
    assert missing.health is Health.NOT_SET_UP
    assert "AUDIT_READER_DATABASE_URL" in missing.detail
