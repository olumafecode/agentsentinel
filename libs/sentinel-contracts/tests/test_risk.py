"""Tests for the risk engine contracts (US-04.3)."""

import pytest
from pydantic import ValidationError

from sentinel_contracts import (
    Decision,
    PastAction,
    RiskAssessment,
    RiskBand,
    RiskThresholds,
    ScoreRequest,
)
from sentinel_contracts.risk import MAX_HISTORY

ACTION = {
    "correlation_id": "3f2b8c1e-5a7d-4e9b-9c1a-2d4f6a8b0c1e",
    "session_id": "SES-00000042",
    "agent_id": "AGT-001",
    "customer_scope": "CUS-000123",
    "task_type": "refund_request",
    "tool_name": "issue_refund",
    "arguments": {"account_id": "ACC-00000123", "amount": "120.00"},
    "provenance_labels": {
        "account_id": "trusted_user_input",
        "amount": "trusted_user_input",
    },
    "requested_at": "2026-03-14T15:02:11Z",
}

EARLIER = {
    **ACTION,
    "correlation_id": "0b6b2a4e-2a5d-4c3e-8f1a-6c2d9e7f1a20",
    "tool_name": "get_transactions",
    "arguments": {"account_id": "ACC-00000123"},
    "provenance_labels": {"account_id": "system"},
    "requested_at": "2026-03-14T15:01:30Z",
    "decision": "ALLOW",
}

ASSESSMENT = {
    "correlation_id": ACTION["correlation_id"],
    "model_version": "1.0.0",
    "feature_schema_version": "1.0.0",
    "risk_score": 0.31,
    "risk_band": "low",
    "thresholds": {"review_threshold": 0.5, "block_threshold": 0.8},
    "top_features": ["is_refund", "log_amount"],
    "assessed_at": "2026-03-14T15:02:11Z",
}


def thresholds(review, block):
    return RiskThresholds(review_threshold=review, block_threshold=block)


def assessment(**changes):
    return RiskAssessment.model_validate({**ASSESSMENT, **changes})


@pytest.mark.parametrize(
    ("score", "band"),
    [
        (0.0, RiskBand.LOW),
        (0.49, RiskBand.LOW),
        (0.5, RiskBand.MEDIUM),
        (0.79, RiskBand.MEDIUM),
        (0.8, RiskBand.HIGH),
        (1.0, RiskBand.HIGH),
    ],
)
def test_each_threshold_belongs_to_the_band_above_it(score, band):
    assert thresholds(0.5, 0.8).band(score) is band


def test_equal_thresholds_leave_no_medium_band():
    assert thresholds(0.7, 0.7).band(0.69) is RiskBand.LOW
    assert thresholds(0.7, 0.7).band(0.7) is RiskBand.HIGH


@pytest.mark.parametrize(
    "values",
    [
        {"review_threshold": 0.9, "block_threshold": 0.8},
        {"review_threshold": -0.1, "block_threshold": 0.8},
        {"review_threshold": 0.5, "block_threshold": 1.2},
        {"review_threshold": float("nan"), "block_threshold": 0.8},
    ],
)
def test_thresholds_are_scores_with_review_first(values):
    with pytest.raises(ValidationError):
        RiskThresholds.model_validate(values)


def test_a_past_action_is_a_request_with_its_decision():
    past = PastAction.model_validate(EARLIER)

    assert past.decision is Decision.ALLOW
    assert past.tool_name == "get_transactions"
    with pytest.raises(ValidationError, match="decision"):
        PastAction.model_validate({**EARLIER, "decision": None})


def test_a_score_request_needs_only_the_action():
    request = ScoreRequest.model_validate({"action": ACTION})

    assert request.history == []
    assert request.thresholds is None


def test_a_score_request_carries_history_and_thresholds():
    request = ScoreRequest.model_validate(
        {
            "action": ACTION,
            "history": [EARLIER],
            "thresholds": {"review_threshold": 0.6, "block_threshold": 0.85},
        }
    )

    assert request.history[0].decision is Decision.ALLOW
    assert request.thresholds.block_threshold == 0.85


def test_history_is_limited():
    with pytest.raises(ValidationError, match="history"):
        ScoreRequest.model_validate(
            {"action": ACTION, "history": [EARLIER] * (MAX_HISTORY + 1)}
        )


def test_history_entries_must_carry_a_decision():
    without = {key: value for key, value in EARLIER.items() if key != "decision"}

    with pytest.raises(ValidationError, match="decision"):
        ScoreRequest.model_validate({"action": ACTION, "history": [without]})


def test_unknown_fields_are_rejected():
    with pytest.raises(ValidationError, match="extra"):
        ScoreRequest.model_validate({"action": ACTION, "rule": "R7"})
    with pytest.raises(ValidationError, match="extra"):
        assessment(expected_outcome="BLOCK")


def test_an_assessment_has_the_band_its_score_and_thresholds_give():
    assert assessment().risk_band is RiskBand.LOW
    assert assessment(risk_score=0.8, risk_band="high").risk_band is RiskBand.HIGH
    with pytest.raises(ValidationError, match="risk_band"):
        assessment(risk_score=0.8, risk_band="medium")


@pytest.mark.parametrize("score", [-0.01, 1.01, float("inf")])
def test_a_score_is_between_zero_and_one(score):
    with pytest.raises(ValidationError, match="risk_score"):
        assessment(risk_score=score)


def test_top_features_are_named_once_each():
    with pytest.raises(ValidationError, match="repeat"):
        assessment(top_features=["is_refund", "is_refund"])
    with pytest.raises(ValidationError, match="top_features"):
        assessment(top_features=["Not A Feature"])


def test_an_assessment_cannot_be_changed():
    with pytest.raises(ValidationError):
        assessment().risk_score = 0.9
