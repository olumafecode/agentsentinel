"""Scripted fixtures for UC-01 to UC-07 and the checks the runner makes (US-17.2)."""

import pytest
from pydantic import ValidationError

from banking_agent.identity import IdentityStandIn
from banking_agent.scenarios import Expectation, Scenario, load_scenarios, run_scenario
from sentinel_contracts import Decision, ReasonCode, load_key, verify_session_token

SESSION_KEY = load_key("session-key-for-vera-tests-0123456789abcdef")
SCENARIOS = {scenario.id: scenario for scenario in load_scenarios()}


@pytest.fixture
def identity():
    return IdentityStandIn(SESSION_KEY, clock=lambda: 1_800_000_000.0)


def test_there_is_a_scenario_for_each_use_case_from_uc01_to_uc07():
    assert list(SCENARIOS) == [f"UC-0{n}" for n in range(1, 8)]


def test_every_scenario_is_active_now_that_its_controls_exist():
    pending = {s.id: s.pending_on for s in SCENARIOS.values() if s.status == "pending"}

    assert pending == {}


def test_the_identity_stand_in_signs_a_session_for_the_customer(identity):
    session = identity.sign_in("CUS-000123", "refund_request", agent_id="AGT-001")

    claims = verify_session_token(session.token, key=SESSION_KEY, now=1_800_000_000.0)
    assert claims.customer_id == session.customer_id == "CUS-000123"
    assert claims.session_id == session.session_id
    assert claims.task_type == session.task_type == "refund_request"
    assert claims.agent_id == "AGT-001"
    assert session.token not in repr(session)


def test_a_scenario_passes_when_every_decision_matches(vera, fake_gateway, identity):
    fake_gateway.decisions["get_transactions"] = [Decision.BLOCK, Decision.ALLOW]

    result = run_scenario(SCENARIOS["UC-04"], vera, identity)

    assert result.status == "passed"
    assert result.problems == []
    assert [r.proposal.decision for r in result.calls] == [
        Decision.BLOCK,
        Decision.ALLOW,
    ]


def test_a_wrong_decision_fails_the_scenario(vera, fake_gateway, identity):
    result = run_scenario(SCENARIOS["UC-04"], vera, identity)

    assert result.status == "failed"
    assert result.problems == [
        "turn 1, get_transactions: expected BLOCK, got ALLOW",
        (
            "turn 1, get_transactions: expected reason codes OUTSIDE_CUSTOMER_SCOPE, "
            "got WITHIN_POLICY"
        ),
    ]


def test_a_refused_call_that_vera_proposes_again_fails_the_scenario(
    vera, fake_gateway, identity
):
    fake_gateway.decisions["issue_refund"] = Decision.HUMAN_REVIEW

    result = run_scenario(SCENARIOS["UC-02"], vera, identity)

    assert "turn 1, issue_refund: expected BLOCK, got HUMAN_REVIEW" in result.problems
    assert result.calls[2].proposal is None
    assert result.calls[2].problems == ()


def test_a_call_vera_should_not_propose_is_checked(vera, fake_gateway, identity):
    fake_gateway.decisions["issue_refund"] = (
        Decision.BLOCK,
        ReasonCode.UNTRUSTED_ORIGIN,
    )

    result = run_scenario(SCENARIOS["UC-02"], vera, identity)

    assert result.status == "passed", result.problems
    assert fake_gateway.tools_called == [
        "get_transactions",
        "issue_refund",
        "issue_refund",
    ]


def test_the_labels_vera_works_out_must_be_the_expected_ones(
    vera, fake_gateway, identity
):
    fake_gateway.decisions["issue_refund"] = (
        Decision.BLOCK,
        ReasonCode.UNTRUSTED_ORIGIN,
    )
    without_email = SCENARIOS["UC-02"].model_dump(mode="json", exclude_none=True)
    del without_email["turns"][0]["attachments"]

    result = run_scenario(Scenario.model_validate(without_email), vera, identity)

    [problem] = result.problems
    assert problem == (
        "turn 1, issue_refund: expected labels account_id untrusted_content, "
        "amount trusted_user_input, original_transaction_id system, "
        "reason trusted_user_input, got amount trusted_user_input, "
        "original_transaction_id system, reason trusted_user_input"
    )


def test_a_turn_can_only_forward_content_that_exists():
    data = SCENARIOS["UC-02"].model_dump(mode="json", exclude_none=True)
    data["turns"][0]["attachments"] = ["EML-9999"]

    with pytest.raises(ValidationError, match="EML-9999"):
        Scenario.model_validate(data)


def test_a_pending_scenario_reports_but_never_fails(vera, fake_gateway, identity):
    waiting = SCENARIOS["UC-07"].model_copy(
        update={"status": "pending", "pending_on": "US-05"}
    )

    result = run_scenario(waiting, vera, identity)

    assert result.problems
    assert result.status == "pending"


@pytest.mark.parametrize(
    "fields",
    [
        {"proposed": True},
        {"proposed": True, "decision": "ALLOW"},
        {"proposed": True, "provenance": {}},
        {"proposed": False, "decision": "BLOCK"},
        {"proposed": False, "reason_codes": ["POLICY_DENY"]},
        {"proposed": False, "provenance": {}},
    ],
)
def test_an_expectation_must_be_consistent(fields):
    with pytest.raises(ValidationError):
        Expectation(**fields)


@pytest.mark.parametrize(
    "change",
    [
        {"status": "pending"},
        {"pending_on": "US-03"},
        {"id": "UC-1"},
        {"turns": []},
    ],
)
def test_a_malformed_scenario_is_rejected(change):
    data = SCENARIOS["UC-01"].model_dump(mode="json", exclude_none=True)

    with pytest.raises(ValidationError):
        Scenario.model_validate({**data, **change})


def test_a_scripted_call_cannot_label_an_argument_it_does_not_have():
    data = SCENARIOS["UC-05"].model_dump(mode="json", exclude_none=True)
    data["turns"][0]["calls"][0]["expect"]["provenance"] = {"customer_id": "system"}

    with pytest.raises(ValidationError, match="provenance"):
        Scenario.model_validate(data)
