"""Training, the committed model and its card, and the training commands (US-04.2)."""

import json
import shutil

import numpy as np
import pytest

import ml.training.risk.__main__ as cli
from data.synthetic.dataset.files import load_manifest
from ml.training.risk.candidates import CANDIDATES
from ml.training.risk.evaluate import TARGETS
from ml.training.risk.rows import policy_settings
from ml.training.risk.train import (
    MODEL_VERSION,
    SCORE_TOLERANCE,
    card_json,
    differences,
    write,
)
from risk_engine.card import CARD_FILE, ModelCard
from risk_engine.model import MODEL_DIR, RiskModel


@pytest.fixture(scope="module")
def committed():
    return RiskModel.load()


def test_the_committed_model_is_what_training_gives(trained, committed):
    assert differences(committed.card, trained.card) == []
    gap = np.abs(
        committed.scores(trained.validation_features) - trained.validation_scores
    )
    assert gap.max() <= SCORE_TOLERANCE


def test_the_committed_model_has_the_current_version(committed):
    assert committed.card.model_version == MODEL_VERSION


def test_the_model_uses_the_bank_policy_settings_in_force(committed):
    """Fails when the bank policy or the tool catalogue changes: retrain the model
    with 'py -m ml.training.risk train' after bumping MODEL_VERSION."""
    assert committed.card.settings == policy_settings()


def test_the_card_records_the_frozen_train_and_validation_splits(committed):
    manifest = load_manifest()
    dataset = committed.card.dataset

    assert dataset.generator_version == manifest["generator_version"]
    assert dataset.seed == manifest["seed"]
    for info, split in ((dataset.train, "train"), (dataset.validation, "validation")):
        frozen = manifest["splits"][split]
        assert info.sha256 == frozen["sha256"]
        assert info.rows == frozen["rows"]
        left_out = sum(info.left_out.values())
        assert info.used + left_out == frozen["rows"]
        assert sum(info.outcomes.values()) == info.used
        counts = frozen["expected_outcome"]
        assert info.outcomes["ALLOW"] == counts["ALLOW"]
        assert info.outcomes["REVIEW"] == counts["HUMAN_REVIEW"]
        assert (
            info.outcomes["STOP"] + left_out == counts["BLOCK"] + counts["QUARANTINE"]
        )


def test_every_candidate_is_reported_and_the_chosen_one_meets_the_targets(committed):
    card = committed.card
    reported = [result.name for result in card.candidates]

    assert reported == [candidate.name for candidate in CANDIDATES]
    assert reported[0] == "logistic_regression"
    assert not next(
        r for r in card.candidates if r.name == "isolation_forest"
    ).selectable
    chosen = card.chosen
    assert chosen.selectable
    assert chosen.agreement == max(
        r.agreement for r in card.candidates if r.selectable and r.agreement
    )
    assert chosen.block.precision >= TARGETS.precision_at_least
    assert chosen.block.false_positive_rate < TARGETS.false_positive_rate_below
    assert chosen.review.false_positive_rate < TARGETS.false_positive_rate_below
    assert chosen.review.threshold <= chosen.block.threshold


def test_left_out_rows_are_counted_where_the_card_says(trained, committed):
    assert trained.card.dataset == committed.card.dataset
    assert set(committed.card.dataset.train.left_out) <= {
        "outside_customer_scope",
        "invalid_tool_arguments",
        "refund_above_original",
    }


def test_differences_name_what_changed_and_ignore_tiny_shifts(committed):
    card = committed.card
    data = card.model_dump(mode="json")
    data["feature_names"][0] = "renamed"
    data["candidates"][0]["log_loss"] += 0.0001
    data["artifact_sha256"] = "0" * 64
    data["libraries"]["numpy"] = "0.0.0"

    found = differences(card, ModelCard.model_validate(data))

    old_name = card.feature_names[0]
    assert found == [
        f"feature_names[0] is 'renamed', the committed card says {old_name!r}"
    ]


def test_a_new_scikit_learn_version_is_a_difference(committed):
    data = committed.card.model_dump(mode="json")
    data["libraries"]["scikit-learn"] = "9.9.9"

    installed = committed.card.libraries["scikit-learn"]
    expected = (
        f"libraries.scikit-learn is '9.9.9', the committed card says {installed!r}"
    )
    assert differences(committed.card, ModelCard.model_validate(data)) == [expected]


# ------------------------------------------------------------------ commands
@pytest.fixture
def train_once(monkeypatch, trained):
    """The commands with the session's training run, so each test does not retrain."""
    monkeypatch.setattr(cli, "train", lambda data: trained)


def test_train_writes_a_model_the_service_loads(train_once, tmp_path, capsys):
    assert cli.main(["train", "--model", str(tmp_path)]) == 0

    loaded = RiskModel.load(tmp_path)
    assert loaded.card.model_version == MODEL_VERSION
    assert "(chosen)" in capsys.readouterr().out


def test_train_leaves_an_identical_model_alone(train_once, tmp_path, capsys):
    shutil.copytree(MODEL_DIR, tmp_path, dirs_exist_ok=True)
    before = (tmp_path / CARD_FILE).read_bytes()

    assert cli.main(["train", "--model", str(tmp_path)]) == 0
    assert "nothing was written" in capsys.readouterr().out
    assert (tmp_path / CARD_FILE).read_bytes() == before


def test_train_refuses_to_replace_a_different_model_of_the_same_version(
    train_once, trained, tmp_path, capsys
):
    write(trained, tmp_path)
    card = json.loads((tmp_path / CARD_FILE).read_text(encoding="utf-8"))
    card["thresholds"]["block_threshold"] = 0.99
    (tmp_path / CARD_FILE).write_text(json.dumps(card), encoding="utf-8")

    assert cli.main(["train", "--model", str(tmp_path)]) == 1
    assert "Bump MODEL_VERSION" in capsys.readouterr().err
    assert (
        json.loads((tmp_path / CARD_FILE).read_text())["thresholds"]
        == card["thresholds"]
    )


def test_check_passes_for_the_committed_model(train_once, capsys):
    assert cli.main(["check"]) == 0
    assert "matches what training gives" in capsys.readouterr().out


def test_check_fails_for_a_different_model(train_once, trained, tmp_path, capsys):
    write(trained, tmp_path)
    card = json.loads((tmp_path / CARD_FILE).read_text(encoding="utf-8"))
    card["candidates"][0]["average_precision"] = 0.5
    (tmp_path / CARD_FILE).write_text(json.dumps(card), encoding="utf-8")

    assert cli.main(["check", "--model", str(tmp_path)]) == 1
    assert "candidates[0].average_precision" in capsys.readouterr().err


def test_report_prints_every_candidate(capsys):
    assert cli.main(["report"]) == 0

    out = capsys.readouterr().out
    for candidate in CANDIDATES:
        assert f"| {candidate.name}" in out
    assert "(check only)" in out


def test_train_explains_missing_split_files(tmp_path, capsys):
    assert cli.main(["train", "--data", str(tmp_path), "--model", str(tmp_path)]) == 1
    assert "py -m data.synthetic.dataset write" in capsys.readouterr().err


def test_the_card_file_is_written_as_card_json_gives_it(trained, tmp_path):
    write(trained, tmp_path)

    assert (tmp_path / CARD_FILE).read_text(encoding="utf-8") == card_json(trained.card)
    assert card_json(trained.card).endswith("}\n")
