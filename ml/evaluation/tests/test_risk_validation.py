"""What the evaluation notebook reports about the risk model (US-04.5)."""

import json
import shutil
from collections import Counter

import numpy as np
import pytest

import ml.training.risk.train as training
from data.synthetic.models import DatasetSplit
from ml.evaluation.risk import validation
from ml.evaluation.risk.figures import score_strips
from ml.training.risk.evaluate import band_matrix
from risk_engine.card import CARD_FILE
from risk_engine.model import MODEL_DIR, RiskModel
from risk_engine.outcomes import Outcome


@pytest.fixture(scope="module")
def read_splits():
    return []


@pytest.fixture(scope="module")
def evaluation(read_splits):
    """One evaluation, recording which splits training reads."""
    original = training.read_split

    def spy(split, *args, **kwargs):
        read_splits.append(split)
        return original(split, *args, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(training, "read_split", spy)
        yield validation.evaluate()


def test_it_describes_the_committed_model(evaluation):
    assert evaluation.card == RiskModel.load().card


def test_the_test_split_is_never_read(evaluation, read_splits):
    assert read_splits == [DatasetSplit.TRAIN, DatasetSplit.VALIDATION]


def test_every_validation_action_is_scored_by_every_candidate(evaluation):
    names = {candidate.name for candidate in evaluation.card.candidates}

    assert len(evaluation.actions) == evaluation.card.dataset.validation.rows
    assert all(set(action.scores) == names for action in evaluation.actions)


def test_the_left_out_actions_are_the_ones_the_card_counts(evaluation):
    info = evaluation.card.dataset.validation
    reasons = Counter(", ".join(action.hidden) for action in evaluation.left_out)

    assert len(evaluation.used) == info.used
    assert dict(reasons) == info.left_out


def test_the_shipped_scores_give_the_bands_on_the_card(evaluation):
    card = evaluation.card
    chosen = evaluation.candidate(card.algorithm)
    outcomes = np.array([int(action.outcome) for action in evaluation.used])
    scores = np.array([action.scores[card.algorithm] for action in evaluation.used])

    assert band_matrix(outcomes, scores, card.thresholds) == chosen.bands


def test_the_family_table_counts_every_action_the_model_is_judged_on(evaluation):
    lines = validation.families_table(evaluation).splitlines()[2:]
    counts = [int(line.split(" | ")[1]) for line in lines]

    assert sum(counts) == len(evaluation.used)


def test_the_choice_is_explained_from_the_card(evaluation):
    text = validation.choice_text(evaluation)

    assert f"model {evaluation.card.model_version}" in text
    assert "tie on band agreement, so the lower log loss decides" in text


def test_every_left_out_action_names_the_layer_that_stops_it(evaluation):
    table = validation.left_out_table(evaluation)

    assert table.count("\n") == len(evaluation.left_out) + 1
    assert all(
        validation.DECIDED_BY[check] in table
        for action in evaluation.left_out
        for check in action.hidden
    )


def test_the_figure_has_a_panel_for_each_candidate(evaluation):
    figure = score_strips(evaluation)

    visible = [axis for axis in figure.axes if axis.get_visible()]
    assert len(visible) == len(evaluation.card.candidates)
    assert visible[1].get_title(loc="left") == "Gradient Boosting, comparator (chosen)"


def test_another_model_than_the_one_training_gives_is_refused(tmp_path):
    shutil.copytree(MODEL_DIR, tmp_path, dirs_exist_ok=True)
    card = json.loads((tmp_path / CARD_FILE).read_text(encoding="utf-8"))
    card["thresholds"]["review_threshold"] = 0.3
    (tmp_path / CARD_FILE).write_text(json.dumps(card), encoding="utf-8")

    with pytest.raises(validation.EvaluationError, match="thresholds.review"):
        validation.evaluate(tmp_path)


def test_a_markdown_table_has_a_header_a_rule_and_its_rows():
    assert validation.markdown(["A", "B"], [[1, "x"], [2, "y"]]) == (
        "| A | B |\n|---|---|\n| 1 | x |\n| 2 | y |"
    )


def test_every_outcome_has_a_band_it_should_get():
    assert [validation.expected_band(o).value for o in Outcome] == [
        "low",
        "medium",
        "high",
    ]
