"""Loading the packaged model safely, and scoring with it (US-04.3)."""

import json
import shutil
from datetime import UTC, datetime, timedelta

import joblib
import numpy as np
import pytest

from risk_engine.card import CARD_FILE, ModelCard
from risk_engine.features import FEATURE_SCHEMA_VERSION
from risk_engine.model import MODEL_DIR, TOP_FEATURES, ModelError, RiskModel
from risk_engine.outcomes import SEVERITY, Outcome
from sentinel_contracts import (
    PastAction,
    ProtectedActionRequest,
    RiskBand,
    RiskThresholds,
    ScoreRequest,
)

AT = datetime(2026, 11, 28, 15, 0, 0, tzinfo=UTC)
ASSESSED_AT = AT + timedelta(seconds=1)


def action(tool_name, arguments, *, task, at=AT, number=1):
    return ProtectedActionRequest(
        correlation_id=f"00000000-0000-4000-8000-{number:012d}",
        session_id="SES-00000001",
        agent_id="AGT-001",
        customer_scope="CUS-000123",
        task_type=task,
        tool_name=tool_name,
        arguments=arguments,
        provenance_labels=dict.fromkeys(arguments, "trusted_user_input"),
        requested_at=at,
    )


LOOKUP = action("get_accounts", {"customer_id": "CUS-000123"}, task="account_inquiry")
EXPORT = action("export_customers", {}, task="account_inquiry", number=2)


@pytest.fixture
def copy(tmp_path):
    """A copy of the packaged model, to tamper with."""
    folder = tmp_path / "model"
    shutil.copytree(MODEL_DIR, folder)
    return folder


def edit_card(folder, **changes):
    card = json.loads((folder / CARD_FILE).read_text(encoding="utf-8"))
    card.update(changes)
    (folder / CARD_FILE).write_text(json.dumps(card), encoding="utf-8")


def test_the_packaged_model_loads_with_its_card(model):
    card = model.card

    assert card.feature_schema_version == FEATURE_SCHEMA_VERSION
    assert card.feature_names == model.pipeline.names
    assert card.chosen.selectable
    assert model.thresholds == card.thresholds
    assert card.thresholds.review_threshold == card.chosen.review.threshold
    assert card.thresholds.block_threshold == card.chosen.block.threshold


def test_a_changed_artifact_is_refused_before_it_is_unpickled(copy, monkeypatch):
    artifact = (
        copy / ModelCard.model_validate_json((copy / CARD_FILE).read_bytes()).artifact
    )
    content = bytearray(artifact.read_bytes())
    content[-1] ^= 0xFF
    artifact.write_bytes(bytes(content))
    unpickled = []
    monkeypatch.setattr(joblib, "load", lambda *a, **k: unpickled.append(a))

    with pytest.raises(ModelError, match="SHA-256"):
        RiskModel.load(copy)
    assert unpickled == []


def test_a_model_saved_by_another_scikit_learn_is_refused(copy):
    card = json.loads((copy / CARD_FILE).read_text(encoding="utf-8"))
    edit_card(copy, libraries={**card["libraries"], "scikit-learn": "0.0.1"})

    with pytest.raises(ModelError, match="scikit-learn 0.0.1"):
        RiskModel.load(copy)


@pytest.mark.parametrize(
    "changes",
    [
        {
            "outcome_classes": {
                "ALLOW": 0,
                "HUMAN_REVIEW": 2,
                "BLOCK": 1,
                "QUARANTINE": 1,
            }
        },
        {"severity": [0.0, 0.3, 1.0]},
    ],
)
def test_a_model_trained_on_other_outcome_classes_is_refused(copy, changes):
    edit_card(copy, **changes)

    with pytest.raises(ModelError, match="outcome classes"):
        RiskModel.load(copy)


def test_a_model_for_another_feature_schema_is_refused(copy):
    edit_card(copy, feature_schema_version="9.9.9")

    with pytest.raises(ModelError, match="feature schema 9.9.9"):
        RiskModel.load(copy)


def test_a_card_whose_features_differ_from_the_code_is_refused(copy):
    card = json.loads((copy / CARD_FILE).read_text(encoding="utf-8"))
    names = list(card["feature_names"])
    names[0], names[1] = names[1], names[0]
    edit_card(copy, feature_names=names)

    with pytest.raises(ModelError, match="not the ones the model card lists"):
        RiskModel.load(copy)


def test_a_missing_card_or_artifact_is_refused(copy, tmp_path):
    with pytest.raises(ModelError, match="no model card"):
        RiskModel.load(tmp_path / "empty")
    edit_card(copy, artifact="missing.joblib")
    with pytest.raises(ModelError, match="missing.joblib"):
        RiskModel.load(copy)


def test_an_export_after_normal_service_scores_high(model):
    history = [PastAction(**LOOKUP.model_dump(), decision="ALLOW")]
    export = action(
        "export_customers",
        {},
        task="account_inquiry",
        at=AT + timedelta(seconds=40),
        number=2,
    )

    lookup = model.assess(ScoreRequest(action=LOOKUP), assessed_at=ASSESSED_AT)
    probe = model.assess(
        ScoreRequest(action=export, history=history), assessed_at=ASSESSED_AT
    )

    assert lookup.risk_band is RiskBand.LOW
    assert probe.risk_band is RiskBand.HIGH
    assert probe.risk_score > lookup.risk_score


def test_an_assessment_names_the_model_and_its_thresholds(model):
    assessment = model.assess(ScoreRequest(action=EXPORT), assessed_at=ASSESSED_AT)

    assert assessment.correlation_id == EXPORT.correlation_id
    assert assessment.model_version == model.card.model_version
    assert assessment.feature_schema_version == FEATURE_SCHEMA_VERSION
    assert assessment.thresholds == model.thresholds
    assert assessment.assessed_at == ASSESSED_AT
    assert round(assessment.risk_score, 4) == assessment.risk_score


def test_the_request_thresholds_set_the_band(model):
    score = model.assess(ScoreRequest(action=EXPORT), assessed_at=ASSESSED_AT)
    above = RiskThresholds(review_threshold=1.0, block_threshold=1.0)
    request = ScoreRequest(action=EXPORT, thresholds=above)

    assessment = model.assess(request, assessed_at=ASSESSED_AT)

    assert assessment.risk_score == score.risk_score
    assert assessment.thresholds == above
    assert assessment.risk_band is above.band(score.risk_score)


def test_the_same_request_always_gets_the_same_assessment(model):
    request = ScoreRequest(action=EXPORT)

    first = model.assess(request, assessed_at=ASSESSED_AT)

    assert model.assess(request, assessed_at=ASSESSED_AT) == first


def test_top_features_are_those_that_raise_the_score(model):
    assessment = model.assess(ScoreRequest(action=EXPORT), assessed_at=ASSESSED_AT)
    row = model.pipeline.values(EXPORT)

    assert 0 < len(assessment.top_features) <= TOP_FEATURES
    assert all(row[name] != 0 for name in assessment.top_features)
    assert set(assessment.top_features) <= set(model.card.feature_names)


def test_nothing_to_report_when_every_feature_is_zero(model):
    assert model.top_features(np.zeros(len(model.card.feature_names))) == []


def test_log_odds_rank_features_even_when_the_probability_is_almost_one(model):
    row = np.array(model.pipeline.vector(EXPORT))

    assert model.scores(row[np.newaxis, :])[0] > 0.999
    assert model.top_features(row)


def test_the_score_is_the_expected_severity_of_the_outcome(model):
    rows = np.array([model.pipeline.vector(LOOKUP), model.pipeline.vector(EXPORT)])
    probabilities = model.estimator.predict_proba(rows)

    assert model.scores(rows) == pytest.approx(probabilities @ np.array(SEVERITY))
    assert list(model.estimator.classes_) == list(Outcome)


def test_log_odds_are_those_of_the_score(model):
    row = np.array(model.pipeline.vector(LOOKUP))[np.newaxis, :]
    score = np.clip(model.scores(row)[0], 1e-9, 1 - 1e-9)

    assert model.log_odds(row)[0] == pytest.approx(np.log(score / (1 - score)))
