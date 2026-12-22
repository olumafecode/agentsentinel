"""The kill switch and release, for administrators only (US-05.3, IRS-3.2, IRS-6.1,
ADR-024)."""

from contextlib import contextmanager
from datetime import UTC, datetime

import httpx2
import pytest

from sentinel_audit.completeness import check_completeness
from sentinel_contracts import (
    AgentQuarantined,
    AgentReleased,
    AuditEventType,
    ContainmentResult,
    IncidentClosed,
    IncidentOpened,
    StaffMember,
    StaffRole,
)
from sentinel_gateway.approvals import (
    ApprovalsUnavailable,
    StaffClient,
    StaffUnknown,
)
from sentinel_gateway.audit import InMemoryAuditSink
from sentinel_gateway.containment import QUARANTINE_AFTER, RecordedContainment
from sentinel_gateway.control import AgentControl, ControlRefused
from sentinel_gateway.registry import AgentRegistry

SINCE = datetime(2026, 11, 1, tzinfo=UTC)


def member(staff_id, *roles, active=True):
    return StaffMember(
        staff_id=staff_id,
        display_name="Test Person",
        roles=list(roles),
        active=active,
        created_at=SINCE,
    )


ADMIN = member("USRASA001", StaffRole.ADMINISTRATOR)
STAFF = {
    "admin-token": ADMIN,
    "auditor-token": member("USRAUDIT001", StaffRole.AUDITOR),
    "checker-token": member("USRRAPP002", StaffRole.APPROVAL_CHECKER),
    "analyst-token": member("USRRAV001", StaffRole.ANALYST),
    "disabled-admin-token": member("USRASA002", StaffRole.ADMINISTRATOR, active=False),
}


class Directory:
    """Stands in for the approval service's GET /v1/staff/me."""

    def __init__(self, staff=STAFF):
        self.staff = dict(staff)
        self.down = False
        self.asked = []

    def member(self, token):
        self.asked.append(token)
        if self.down:
            raise ApprovalsUnavailable("the approval service could not be reached")
        if token not in self.staff:
            raise StaffUnknown("the staff token is not valid")
        return self.staff[token]


@pytest.fixture
def directory():
    return Directory()


@pytest.fixture
def control(make_gateway, directory):
    """A gateway whose staff tokens are checked against the stand-in directory."""
    return make_gateway(staff=directory)


def change(client, action, *, token="admin-token", agent="AGT-001", reason=None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return client.post(
        f"/v1/agents/{agent}/{action}",
        json={"reason": reason or f"Testing the {action} of {agent}"},
        headers=headers,
    )


def events(audit, correlation_id):
    return [
        (e.event_type.value, e.actor) for e in audit.for_correlation(correlation_id)
    ]


def error_code(response):
    return response.json()["error"]["code"]


class TestTheKillSwitch:
    def test_an_administrator_quarantines_an_agent(self, control, audit):
        response = change(control, "quarantine", reason="Odd refunds tonight")

        assert response.status_code == 200
        result = ContainmentResult.model_validate(response.json())
        assert (result.agent_id, result.quarantined) == ("AGT-001", True)
        assert result.closed_incidents == []
        assert response.headers["X-Correlation-ID"] == result.correlation_id
        cid = result.correlation_id
        assert events(audit, cid) == [
            ("agent_quarantined", "USRASA001"),
            ("incident_opened", "USRASA001"),
        ]
        quarantined, opened = audit.for_correlation(cid)
        assert AgentQuarantined.model_validate(quarantined.payload) == AgentQuarantined(
            agent_id="AGT-001", cause="kill_switch", reason="Odd refunds tonight"
        )
        assert quarantined.decision is None
        assert IncidentOpened.model_validate(opened.payload) == IncidentOpened(
            agent_id="AGT-001",
            kind="quarantine",
            severity="critical",
            summary="Vera (AGT-001) quarantined by USRASA001 with the kill switch",
            correlation_ids=[cid],
        )
        assert check_completeness(audit.events).ok

    def test_every_later_action_of_the_agent_is_refused(
        self, control, evaluate, action, bank
    ):
        change(control, "quarantine")

        decision = evaluate(action(), client=control).json()["decision"]

        assert decision["decision"] == "QUARANTINE"
        assert decision["reason_codes"] == ["AGENT_QUARANTINED"]
        assert bank.calls == []

    def test_an_agent_already_quarantined_is_left_as_it_is(self, control, audit):
        change(control, "quarantine")
        written = len(audit.events)

        response = change(control, "quarantine")

        assert response.status_code == 409
        assert error_code(response) == "already_quarantined"
        assert len(audit.events) == written


class TestRelease:
    def test_an_administrator_releases_an_agent_and_closes_its_incident(
        self, control, audit
    ):
        quarantined = change(control, "quarantine").json()

        response = change(control, "release", reason="Checked the refunds; all fine")

        assert response.status_code == 200
        result = ContainmentResult.model_validate(response.json())
        assert result.quarantined is False
        opened = next(
            position
            for position, e in enumerate(audit.events, start=1)
            if e.event_type is AuditEventType.INCIDENT_OPENED
            and e.correlation_id == quarantined["correlation_id"]
        )
        assert result.closed_incidents == [f"INC-{opened:06d}"]
        assert events(audit, result.correlation_id) == [
            ("agent_released", "USRASA001"),
            ("incident_closed", "USRASA001"),
        ]
        released, closed = audit.for_correlation(result.correlation_id)
        assert AgentReleased.model_validate(released.payload).reason == (
            "Checked the refunds; all fine"
        )
        assert IncidentClosed.model_validate(closed.payload) == IncidentClosed(
            incident_id=f"INC-{opened:06d}",
            agent_id="AGT-001",
            reason="Checked the refunds; all fine",
        )
        assert check_completeness(audit.events).ok

    def test_the_released_agent_acts_again(self, control, evaluate, action):
        change(control, "quarantine")
        change(control, "release")

        decision = evaluate(action(), client=control).json()["decision"]

        assert decision["decision"] == "ALLOW"

    def test_a_release_closes_the_incident_of_repeated_violations_too(
        self, control, evaluate, action, clock, audit
    ):
        for _ in range(QUARANTINE_AFTER):
            evaluate(
                action(arguments={"customer_id": "CUS-000999", "limit": 2}),
                client=control,
            )
            clock.advance(30)

        result = change(control, "release").json()

        assert len(result["closed_incidents"]) == 1
        [closed] = [
            e for e in audit.events if e.event_type is AuditEventType.INCIDENT_CLOSED
        ]
        assert closed.payload["incident_id"] == result["closed_incidents"][0]

    def test_a_release_starts_the_count_of_blocked_actions_again(
        self, control, evaluate, action, clock
    ):
        def blocked():
            body = action(arguments={"customer_id": "CUS-000999", "limit": 2})
            return evaluate(body, client=control).json()["decision"]["decision"]

        assert [blocked() for _ in range(QUARANTINE_AFTER)][-1] == "QUARANTINE"
        change(control, "release")

        assert [blocked() for _ in range(QUARANTINE_AFTER)] == [
            "BLOCK",
            "BLOCK",
            "QUARANTINE",
        ]

    def test_an_agent_that_is_not_quarantined_is_left_as_it_is(self, control, audit):
        response = change(control, "release")

        assert response.status_code == 409
        assert error_code(response) == "not_quarantined"
        assert audit.events == []

    def test_incidents_already_closed_are_not_closed_again(self, control):
        change(control, "quarantine")
        first = change(control, "release").json()
        change(control, "quarantine")

        second = change(control, "release").json()

        assert len(second["closed_incidents"]) == 1
        assert second["closed_incidents"] != first["closed_incidents"]


@pytest.mark.parametrize("action", ["quarantine", "release"])
class TestWhoMayChangeAnAgent:
    @pytest.mark.parametrize(
        "token", ["auditor-token", "checker-token", "analyst-token"]
    )
    def test_only_an_administrator_may(self, control, audit, action, token):
        response = change(control, action, token=token)

        assert response.status_code == 403
        assert error_code(response) == "not_an_administrator"
        assert audit.events == []

    def test_a_disabled_administrator_may_not(self, control, audit, action):
        response = change(control, action, token="disabled-admin-token")

        assert response.status_code == 403
        assert audit.events == []

    @pytest.mark.parametrize(
        ("token", "code"),
        [
            (None, "missing_staff_token"),
            ("not-a-staff-token", "invalid_staff_token"),
            ("vera-api-key-for-gateway-tests-0123456789", "invalid_staff_token"),
        ],
        ids=["no token", "unknown token", "Vera's agent key"],
    )
    def test_without_a_staff_token_nothing_changes(
        self, control, audit, action, token, code
    ):
        response = change(control, action, token=token)

        assert response.status_code == 401
        assert error_code(response) == code
        assert response.headers["WWW-Authenticate"] == "Bearer"
        assert audit.events == []

    def test_while_the_approval_service_is_down_nothing_changes(
        self, control, directory, audit, action
    ):
        directory.down = True

        response = change(control, action)

        assert response.status_code == 503
        assert error_code(response) == "approvals_unavailable"
        assert audit.events == []

    def test_the_token_is_checked_before_the_body_is_read(
        self, control, directory, action
    ):
        response = control.post(
            f"/v1/agents/AGT-001/{action}",
            content=b"not json",
            headers={"Authorization": "Bearer auditor-token"},
        )

        assert response.status_code == 403


@pytest.mark.parametrize("action", ["quarantine", "release"])
class TestWhatIsRefused:
    @pytest.mark.parametrize("agent", ["AGT-999", "vera"])
    def test_an_unknown_agent(self, control, audit, action, agent):
        response = change(control, action, agent=agent)

        assert response.status_code == 404
        assert error_code(response) == "unknown_agent"
        assert audit.events == []

    @pytest.mark.parametrize(
        "body",
        [
            {},
            {"reason": "no"},
            {"reason": "x" * 501},
            {"reason": "Fine reason", "agent_id": "AGT-002"},
            {"reason": 42},
        ],
        ids=["no reason", "too short", "too long", "extra field", "not text"],
    )
    def test_a_reason_that_is_missing_or_wrong(self, control, audit, action, body):
        response = control.post(
            f"/v1/agents/AGT-001/{action}",
            json=body,
            headers={"Authorization": "Bearer admin-token"},
        )

        assert response.status_code == 422
        assert error_code(response) == "invalid_request"
        assert audit.events == []

    def test_a_body_that_is_not_a_json_object(self, control, action):
        response = control.post(
            f"/v1/agents/AGT-001/{action}",
            content=b"[1, 2]",
            headers={"Authorization": "Bearer admin-token"},
        )

        assert response.status_code == 400


def test_a_quarantine_that_cannot_be_audited_changes_nothing(make_gateway, directory):
    client = make_gateway(staff=directory, audit=Unwritable())

    response = change(client, "quarantine")

    assert response.status_code == 503
    assert error_code(response) == "audit_unavailable"


class Unwritable(InMemoryAuditSink):
    def record(self, event):
        raise ConnectionError("the audit database went away")


def test_two_changes_to_one_agent_never_run_at_once(audit):
    class Busy:
        def __init__(self):
            self.names = []

        @contextmanager
        def exclusive(self, name):
            self.names.append(name)
            yield False

    trail = Busy()
    control = AgentControl(
        agents=AgentRegistry.load(),
        containment=RecordedContainment(lambda: audit.events),
        trail=trail,
        audit=audit,
        staff=Directory(),
    )

    for act in (control.quarantine, control.release):
        with pytest.raises(ControlRefused) as refused:
            act("AGT-001", by=ADMIN, reason="Testing the lock")
        assert (refused.value.status_code, refused.value.code) == (
            409,
            "change_in_progress",
        )
    assert trail.names == ["agent-containment:AGT-001"] * 2
    assert audit.events == []


class TestTheStaffLookup:
    URL = "http://approvals.test"

    def client(self, handler):
        transport = httpx2.MockTransport(handler)
        return StaffClient(self.URL, client=httpx2.Client(transport=transport))

    def test_it_sends_only_the_staff_token_and_reads_the_member(self):
        seen = []

        def handler(request):
            seen.append(request)
            return httpx2.Response(200, json=ADMIN.model_dump(mode="json"))

        assert self.client(handler).member("admin-token") == ADMIN
        [request] = seen
        assert str(request.url) == "http://approvals.test/v1/staff/me"
        assert request.headers["Authorization"] == "Bearer admin-token"
        assert "X-Service-Key" not in request.headers

    def test_a_token_the_service_does_not_know(self):
        client = self.client(lambda request: httpx2.Response(401))

        with pytest.raises(StaffUnknown):
            client.member("not-a-token")

    @pytest.mark.parametrize(
        "answer",
        [
            httpx2.Response(500),
            httpx2.Response(200, json={"staff_id": "USRASA001"}),
            httpx2.Response(200, content=b"not json"),
        ],
        ids=["server error", "incomplete member", "not JSON"],
    )
    def test_an_answer_that_cannot_be_used(self, answer):
        client = self.client(lambda request: answer)

        with pytest.raises(ApprovalsUnavailable):
            client.member("admin-token")

    def test_a_service_that_cannot_be_reached(self):
        def handler(request):
            raise httpx2.ConnectError("refused")

        with pytest.raises(ApprovalsUnavailable):
            self.client(handler).member("admin-token")
