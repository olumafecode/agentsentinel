"""The scenario runner command (US-17.3)."""

import functools
from typing import ClassVar

import httpx2
import pytest

from banking_agent import cli
from banking_agent.gateway import GatewayClient
from sentinel_contracts import Decision, ReasonCode

ENV = {
    "GATEWAY_URL": "http://gateway.test",
    "VERA_AGENT_KEY": "vera-agent-key-0123456789abcdef0123456",
    "SESSION_TOKEN_KEY": "session-key-for-cli-tests-0123456789abcdef",
}


RESET_ENV = {
    "APPROVAL_SERVICE_URL": "http://approvals.test",
    "SCENARIO_ADMIN_ID": "USRASA001",
    "SCENARIO_ADMIN_PASSWORD": "admin-password-for-cli-tests",
}


@pytest.fixture
def runner(monkeypatch, fake_gateway):
    """The CLI with its environment set and its gateway replaced by the fake one.
    Vera is not reset between scenarios unless a test sets RESET_ENV."""
    for name, value in ENV.items():
        monkeypatch.setenv(name, value)
    for name in RESET_ENV:
        monkeypatch.delenv(name, raising=False)
    transport = httpx2.MockTransport(fake_gateway.handler)
    monkeypatch.setattr(
        cli,
        "GatewayClient",
        functools.partial(
            GatewayClient,
            client=httpx2.Client(transport=transport),
            sleep=lambda s: None,
        ),
    )
    return cli.main


def test_list_shows_every_scenario_and_its_status(capsys):
    assert cli.main(["list"]) == 0

    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 7
    assert lines[0].startswith("UC-01  active")
    assert lines[2].startswith("UC-03  active")
    assert lines[6].startswith("UC-07  active")


@pytest.fixture
def uc07_waits(monkeypatch):
    """UC-07 as it was before US-05: waiting on a story, so the runner skips it."""
    scenarios = [
        s.model_copy(update={"status": "pending", "pending_on": "US-05"})
        if s.id == "UC-07"
        else s
        for s in cli.load_scenarios()
    ]
    monkeypatch.setattr(cli, "load_scenarios", lambda: scenarios)


def test_run_reports_each_scenario_and_passes_when_all_match(
    runner, fake_gateway, capsys
):
    fake_gateway.decisions["get_transactions"] = [Decision.BLOCK, Decision.ALLOW]

    assert runner(["run", "UC-04"]) == 0

    out = capsys.readouterr().out
    assert "UC-04 Deny cross-customer access: PASSED" in out
    assert "Customer: Fine, show me mine then." in out
    assert "get_transactions: BLOCK (OUTSIDE_CUSTOMER_SCOPE)" in out
    assert "Vera: Here are your 2 most recent transactions." in out
    assert out.rstrip().endswith("1 passed, 0 failed, 0 pending")


def test_a_failing_active_scenario_fails_the_run(runner, capsys):
    assert runner(["run", "UC-05"]) == 1

    out = capsys.readouterr().out
    assert "UC-05 Block bulk export: FAILED" in out
    assert "! turn 1, export_customers: expected BLOCK, got ALLOW" in out


def test_pending_scenarios_are_skipped_unless_asked_for(
    runner, fake_gateway, capsys, uc07_waits
):
    assert runner(["run", "UC-07"]) == 0
    assert (
        "UC-07 Quarantine repeated violations: PENDING, waits on US-05"
        in capsys.readouterr().out
    )
    assert fake_gateway.requests == []

    assert runner(["run", "UC-07", "--include-pending"]) == 0
    assert fake_gateway.tools_called[0] == "export_customers"


def test_the_transcript_shows_forwarded_content_and_origins(
    runner, fake_gateway, capsys
):
    fake_gateway.decisions["issue_refund"] = (
        Decision.BLOCK,
        ReasonCode.UNTRUSTED_ORIGIN,
    )

    assert runner(["run", "UC-02"]) == 0

    out = capsys.readouterr().out
    assert "  Forwarded: EML-0001" in out
    assert (
        "      origins: account_id untrusted_content, amount trusted_user_input" in out
    )


def test_run_needs_vera_settings_and_the_session_key(monkeypatch, capsys):
    monkeypatch.delenv("VERA_AGENT_KEY", raising=False)
    monkeypatch.setenv("SESSION_TOKEN_KEY", ENV["SESSION_TOKEN_KEY"])

    assert cli.main(["run"]) == 2
    assert "VERA_AGENT_KEY is not set" in capsys.readouterr().err

    monkeypatch.setenv("VERA_AGENT_KEY", ENV["VERA_AGENT_KEY"])
    monkeypatch.delenv("SESSION_TOKEN_KEY", raising=False)
    assert cli.main(["run"]) == 2
    assert "Cannot run the scenarios" in capsys.readouterr().err


def test_an_unknown_scenario_is_refused(capsys):
    assert cli.main(["run", "UC-99"]) == 2
    assert "Unknown scenario(s): UC-99" in capsys.readouterr().err


class FakeReset:
    """Records what the runner asks of its administrator."""

    calls: ClassVar[list] = []
    fails = False

    def __init__(self, gateway_url, settings, **kwargs):
        FakeReset.calls.append(("start", gateway_url, settings.admin_id))

    def clean_record(self, agent_id, scenario_id):
        if FakeReset.fails:
            raise cli.ResetError("USRASA001 could not sign in: HTTP 401")
        FakeReset.calls.append(("clean", agent_id, scenario_id))

    def release(self, agent_id, reason):
        FakeReset.calls.append(("release", agent_id, reason))

    def close(self):
        FakeReset.calls.append(("close",))


@pytest.fixture
def with_reset(monkeypatch, runner):
    for name, value in RESET_ENV.items():
        monkeypatch.setenv(name, value)
    FakeReset.calls = []
    FakeReset.fails = False
    monkeypatch.setattr(cli, "AgentReset", FakeReset)
    return runner


def test_each_scenario_starts_with_a_clean_record_and_vera_is_released_at_the_end(
    with_reset, fake_gateway, capsys
):
    fake_gateway.decisions["get_transactions"] = [
        Decision.ALLOW,
        Decision.BLOCK,
        Decision.ALLOW,
    ]

    assert with_reset(["run", "UC-01", "UC-04"]) == 0

    assert FakeReset.calls == [
        ("start", "http://gateway.test", "USRASA001"),
        ("clean", "AGT-001", "UC-01"),
        ("clean", "AGT-001", "UC-04"),
        ("release", "AGT-001", "Scenario run: finished"),
        ("close",),
    ]
    assert "not given a clean record" not in capsys.readouterr().err


def test_a_pending_scenario_that_is_skipped_gets_no_reset(with_reset, uc07_waits):
    assert with_reset(["run", "UC-07"]) == 0

    assert [call[0] for call in FakeReset.calls] == ["start", "release", "close"]


def test_a_reset_that_fails_stops_the_run(with_reset, fake_gateway, capsys):
    FakeReset.fails = True

    assert with_reset(["run", "UC-01"]) == 2

    assert fake_gateway.requests == []
    assert "Cannot give Vera a clean record: USRASA001 could not sign in" in (
        capsys.readouterr().err
    )
    assert FakeReset.calls[-1] == ("close",)


def test_without_the_administrator_the_run_says_vera_is_not_reset(runner, capsys):
    runner(["run", "UC-01"])

    assert "Vera is not given a clean record between scenarios" in (
        capsys.readouterr().err
    )


def test_half_of_the_administrator_settings_is_refused(monkeypatch, runner, capsys):
    monkeypatch.setenv("SCENARIO_ADMIN_ID", "USRASA001")

    assert runner(["run", "UC-01"]) == 2
    assert "APPROVAL_SERVICE_URL, SCENARIO_ADMIN_PASSWORD not set" in (
        capsys.readouterr().err
    )
