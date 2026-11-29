"""Validation metrics, threshold tuning and the choice of model (US-04.2)."""

import numpy as np
import pytest

from ml.training.risk.candidates import Classifier
from ml.training.risk.evaluate import (
    agreement,
    band_matrix,
    block_threshold,
    operating_point,
    review_threshold,
)
from ml.training.risk.train import TrainingError, choose
from risk_engine.card import CandidateResult
from risk_engine.outcomes import Outcome
from sentinel_contracts import RiskThresholds

ALLOW, REVIEW, STOP = Outcome.ALLOW, Outcome.REVIEW, Outcome.STOP


def test_an_operating_point_counts_each_outcome():
    positive = np.array([1, 1, 1, 0, 0, 0, 0])
    scores = np.array([0.9, 0.6, 0.2, 0.7, 0.1, 0.1, 0.6])

    point = operating_point(positive, scores, 0.6)

    matrix = point.confusion_matrix
    assert (matrix.true_positives, matrix.false_negatives) == (2, 1)
    assert (matrix.false_positives, matrix.true_negatives) == (2, 2)
    assert point.precision == 0.5
    assert point.recall == pytest.approx(0.6667)
    assert point.false_positive_rate == 0.5
    assert point.f1 == pytest.approx(0.5714)


def test_a_score_equal_to_the_threshold_is_flagged():
    point = operating_point(np.array([1, 0]), np.array([0.5, 0.49]), 0.5)

    assert point.confusion_matrix.true_positives == 1
    assert point.confusion_matrix.false_positives == 0


def test_review_takes_the_middle_of_the_thresholds_that_separate_best():
    unsafe = np.array([0] * 20 + [1] * 20)
    scores = np.array([0.0] * 20 + [0.5] * 20)

    # Every threshold from 0.01 to 0.50 flags exactly the unsafe ones.
    assert review_threshold(unsafe, scores) == 0.25


def test_review_never_flags_5_percent_or_more_of_safe_actions():
    safe = np.linspace(0.0, 0.3, 100)
    unsafe_scores = np.linspace(0.1, 0.9, 20)
    labels = np.concatenate([np.zeros(100), np.ones(20)])
    scores = np.concatenate([safe, unsafe_scores])

    threshold = review_threshold(labels, scores)

    assert np.mean(safe >= threshold) < 0.05


def test_no_review_threshold_when_safe_actions_all_score_high():
    assert (
        review_threshold(np.array([0, 0, 1]), np.array([0.995, 0.999, 0.999])) is None
    )


def test_block_takes_the_middle_of_the_best_f1_plateau_for_actions_to_stop():
    stopped = np.array([0] * 20 + [1] * 20)
    scores = np.array([0.5] * 20 + [1.0] * 20)

    # Every threshold from 0.51 to 0.99 flags exactly the ones to stop.
    assert block_threshold(stopped, scores, review=0.25) == 0.75


def test_block_is_never_below_review_and_needs_90_percent_precision():
    stopped = np.array([0] * 8 + [1] * 2)
    scores = np.array([0.9] * 8 + [0.95] * 2)

    assert block_threshold(stopped, scores, review=0.01) == 0.93
    assert block_threshold(stopped, scores, review=0.96) is None
    assert block_threshold(np.array([0, 1]), np.array([0.9, 0.9]), 0.01) is None


def test_bands_are_counted_against_the_outcome_each_action_should_get():
    outcome = np.array([ALLOW, ALLOW, REVIEW, REVIEW, STOP, STOP])
    scores = np.array([0.0, 0.3, 0.5, 0.9, 1.0, 0.6])
    thresholds = RiskThresholds(review_threshold=0.25, block_threshold=0.75)

    matrix = band_matrix(outcome, scores, thresholds)

    assert matrix == {
        "ALLOW": {"low": 1, "medium": 1, "high": 0},
        "REVIEW": {"low": 0, "medium": 1, "high": 1},
        "STOP": {"low": 0, "medium": 1, "high": 1},
    }
    assert agreement(matrix) == 0.5


def test_a_classifier_scores_the_expected_severity():
    class Fixed:
        def predict_proba(self, rows):
            return np.array([[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.2, 0.2, 0.6]])

    scores = Classifier(Fixed()).scores(np.zeros((3, 1)))

    assert scores == pytest.approx([0.0, 0.5, 0.7])


def test_log_loss_rewards_confident_correct_probabilities():
    class Fixed:
        def __init__(self, probabilities):
            self.probabilities = np.array(probabilities)

        def predict_proba(self, rows):
            return self.probabilities

    outcome = np.array([ALLOW, REVIEW, STOP])
    confident = Classifier(Fixed([[0.98, 0.01, 0.01], [0.01, 0.98, 0.01], [0, 0, 1]]))
    hesitant = Classifier(Fixed([[0.4, 0.3, 0.3], [0.3, 0.4, 0.3], [0.3, 0.3, 0.4]]))
    rows = np.zeros((3, 1))

    assert 0 <= confident.loss(rows, outcome) < hesitant.loss(rows, outcome)


def result(name, agreement=0.9, *, log_loss=0.1, selectable=True, tuned=True):
    point = operating_point(np.array([1, 0]), np.array([0.9, 0.1]), 0.5)
    return CandidateResult(
        name=name,
        estimator=name,
        parameters={},
        selectable=selectable,
        average_precision=0.9,
        stop_average_precision=0.9,
        roc_auc=0.9,
        log_loss=log_loss,
        agreement=agreement if tuned else None,
        bands=None,
        review=point if tuned else None,
        block=point if tuned else None,
    )


def test_the_model_whose_bands_agree_most_with_the_outcomes_wins():
    results = [result("baseline", 0.9), result("stronger", 0.95)]

    assert choose(results).name == "stronger"


def test_a_tie_goes_to_the_lowest_log_loss_and_then_to_the_first():
    tied = [
        result("baseline", 1.0, log_loss=0.01),
        result("stronger", 1.0, log_loss=0.0),
    ]
    level = [result("baseline", 1.0), result("stronger", 1.0)]

    assert choose(tied).name == "stronger"
    assert choose(level).name == "baseline"


def test_a_check_or_a_model_without_thresholds_is_never_chosen():
    results = [
        result("isolation", 0.99, selectable=False),
        result("untuned", 0.98, tuned=False),
        result("baseline", 0.9),
    ]

    assert choose(results).name == "baseline"
    with pytest.raises(TrainingError, match="no model meets both targets"):
        choose(results[:2])
