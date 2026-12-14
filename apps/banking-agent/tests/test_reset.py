"""A clean record for Vera before each scenario (US-05.3, ADR-024)."""

import json
import uuid
from datetime import UTC, datetime

import httpx2
import pytest

from banking_agent.config import ConfigError
from banking_agent.reset import AgentReset, ResetError, ResetSettings
from sentinel_contracts import StaffMember, StaffRole

SETTINGS = ResetSettings(
    approval_service_url="http://approvals.test",
    admin_id="USRASA001",
    admin_password="admin-password-for-tests",
)
ADMIN = StaffMember(
    staff_id="USRASA001",
    display_name="Casey Brooks",
    roles=[StaffRole.ADMINISTRATOR],
    active=True,
    created_at=datetime(2026, 11, 1, tzinfo=UTC),
)


class Admin:
    """Stands in for the approval service's sign-in and the gateway's kill switch
    and release, keeping one agent's status."""

    def __init__(self):
        self.quarantined = False
        self.calls = []
        self.sign_in_status = 200
        self.gateway_status = None

    def approvals(self, request):
        self.calls.append((request.url.path, None))
        if request.url.path == "/v1/staff/sign-out":
            return httpx2.Response(204)
        if self.sign_in_status != 200:
            return error(self.sign_in_status, "invalid_credentials")
        body = json.loads(request.content)
        assert body == {"staff_id": "USRASA001", "password": "admin-password-for-tests"}
        return httpx2.Response(
            200,
            json={
                "token": "admin-token",
                "staff": ADMIN.model_dump(mode="json"),
                "expires_at": "2027-01-15T10:00:00Z",
            },
        )

    def gateway(self, request):
        assert request.headers["Authorization"] == "Bearer admin-token"
        change = request.url.path.rsplit("/", 1)[1]
        reason = json.loads(request.content)["reason"]
        self.calls.append((request.url.path, reason))
        if self.gateway_status is not None:
            return error(self.gateway_status, "not_an_administrator")
        if change == "quarantine" and self.quarantined:
            return error(409, "already_quarantined")
        if change == "release" and not self.quarantined:
            return error(409, "not_quarantined")
        self.quarantined = change == "quarantine"
        return httpx2.Response(
            200,
            json={
                "agent_id": "AGT-001",
                "quarantined": self.quarantined,
                "correlation_id": str(uuid.uuid4()),
                "closed_incidents": [],
            },
        )


def error(status, code):
    return httpx2.Response(status, json={"error": {"code": code, "message": "no"}})


@pytest.fixture
def admin():
    return Admin()


@pytest.fixture
def reset(admin):
    return AgentReset(
        "http://gateway.test",
        SETTINGS,
        gateway_client=httpx2.Client(transport=httpx2.MockTransport(admin.gateway)),
        approvals_client=httpx2.Client(transport=httpx2.MockTransport(admin.approvals)),
    )


def test_a_clean_record_is_a_quarantine_and_a_release(reset, admin):
    reset.clean_record("AGT-001", "UC-04")

    reason = "Scenario run: UC-04 starts from a clean record"
    assert admin.calls == [
        ("/v1/staff/sign-in", None),
        ("/v1/agents/AGT-001/quarantine", reason),
        ("/v1/agents/AGT-001/release", reason),
    ]
    assert admin.quarantined is False


def test_an_agent_left_quarantined_is_only_released(reset, admin):
    admin.quarantined = True

    reset.clean_record("AGT-001", "UC-01")

    assert [path for path, _ in admin.calls][-2:] == [
        "/v1/agents/AGT-001/quarantine",
        "/v1/agents/AGT-001/release",
    ]
    assert admin.quarantined is False


def test_the_administrator_signs_in_once_and_out_at_the_end(reset, admin):
    reset.clean_record("AGT-001", "UC-01")
    reset.clean_record("AGT-001", "UC-02")
    reset.close()

    paths = [path for path, _ in admin.calls]
    assert paths.count("/v1/staff/sign-in") == 1
    assert paths[-1] == "/v1/staff/sign-out"


@pytest.mark.parametrize("quarantined", [True, False])
def test_the_final_release_only_releases_a_quarantined_agent(reset, admin, quarantined):
    admin.quarantined = quarantined

    reset.release("AGT-001", "Scenario run: finished")

    assert admin.quarantined is False


def test_an_administrator_who_cannot_sign_in_stops_the_run(reset, admin):
    admin.sign_in_status = 401

    with pytest.raises(ResetError, match="USRASA001 could not sign in: HTTP 401"):
        reset.clean_record("AGT-001", "UC-01")


def test_a_gateway_that_refuses_the_change_stops_the_run(reset, admin):
    admin.gateway_status = 403

    with pytest.raises(
        ResetError, match="refused to quarantine AGT-001: HTTP 403 not_an_administrator"
    ):
        reset.clean_record("AGT-001", "UC-01")


def test_a_gateway_that_cannot_be_reached_stops_the_run(admin):
    def down(request):
        raise httpx2.ConnectError("refused")

    reset = AgentReset(
        "http://gateway.test",
        SETTINGS,
        gateway_client=httpx2.Client(transport=httpx2.MockTransport(down)),
        approvals_client=httpx2.Client(transport=httpx2.MockTransport(admin.approvals)),
    )

    with pytest.raises(ResetError, match="the gateway could not be reached"):
        reset.clean_record("AGT-001", "UC-01")


RESET_ENV = {
    "APPROVAL_SERVICE_URL": "http://approval-service:8004",
    "SCENARIO_ADMIN_ID": "USRASA001",
    "SCENARIO_ADMIN_PASSWORD": "admin-password-for-tests",
}


class TestSettings:
    ENV = RESET_ENV

    def test_all_three_settings_give_the_reset(self):
        settings = ResetSettings.from_env(self.ENV)

        assert settings.admin_id == "USRASA001"
        assert "admin-password" not in repr(settings)

    def test_none_of_them_means_no_reset(self):
        assert ResetSettings.from_env({}) is None

    def test_some_but_not_all_is_an_error(self):
        with pytest.raises(ConfigError, match="SCENARIO_ADMIN_PASSWORD not set"):
            ResetSettings.from_env(
                {k: v for k, v in self.ENV.items() if k != "SCENARIO_ADMIN_PASSWORD"}
            )

    def test_the_approval_service_needs_a_web_address(self):
        with pytest.raises(ConfigError, match="APPROVAL_SERVICE_URL must start"):
            ResetSettings.from_env({**self.ENV, "APPROVAL_SERVICE_URL": "approvals"})
