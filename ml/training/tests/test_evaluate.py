"""Validation metrics, threshold tuning and the choice of model (US-04.2)."""

import numpy as np
import pytest

from ml.training.risk.evaluate import (
    block_threshold,
    operating_point,
    probability_loss,
    review_threshold,
)
from ml.training.risk.train import TrainingError, choose
from risk_engine.card import CandidateResult


def test_an_operating_point_counts_each_outcome():
    unsafe = np.array([1, 1, 1, 0, 0, 0, 0])
    scores = np.array([0.9, 0.6, 0.2, 0.7, 0.1, 0.1, 0.6])

    point = operating_point(unsafe, scores, 0.6)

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


def test_review_is_the_lowest_threshold_flagging_under_5_percent_of_safe_actions():
    safe = np.linspace(0.0, 0.3, 100)
    unsafe = np.full(10, 0.8)
    scores = np.concatenate([safe, unsafe])
    labels = np.concatenate([np.zeros(100), np.ones(10)])

    threshold = review_threshold(labels, scores)

    assert np.mean(safe >= threshold) < 0.05
    assert np.mean(safe >= threshold - 0.01) >= 0.05


def test_no_review_threshold_when_safe_actions_all_score_high():
    labels = np.array([0, 0, 1])
    scores = np.array([0.995, 0.999, 0.999])

    assert review_threshold(labels, scores) is None


def test_block_takes_the_middle_of_the_best_f1_plateau():
    labels = np.array([0] * 20 + [1] * 20)
    scores = np.array([0.05] * 20 + [0.95] * 20)

    threshold = block_threshold(labels, scores, review=0.01)

    # Every threshold from 0.06 to 0.95 flags exactly the unsafe ones.
    assert threshold == 0.5


def test_block_is_never_below_review_and_needs_90_percent_precision():
    labels = np.array([0] * 8 + [1] * 2)
    scores = np.array([0.9] * 8 + [0.95] * 2)

    assert block_threshold(labels, scores, review=0.01) == 0.93
    assert block_threshold(labels, scores, review=0.96) is None
    assert block_threshold(np.array([0, 1]), np.array([0.9, 0.9]), 0.01) is None


def result(name, average_precision, *, log_loss=0.1, selectable=True, tuned=True):
    point = operating_point(np.array([1, 0]), np.array([0.9, 0.1]), 0.5)
    return CandidateResult(
        name=name,
        estimator=name,
        parameters={},
        selectable=selectable,
        average_precision=average_precision,
        roc_auc=average_precision,
        log_loss=log_loss,
        review=point if tuned else None,
        block=point if tuned else None,
    )


def test_the_highest_average_precision_wins():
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


def test_log_loss_rewards_confident_correct_scores():
    unsafe = np.array([0, 0, 1, 1])

    confident = probability_loss(unsafe, np.array([0.0, 0.01, 0.99, 1.0]))
    hesitant = probability_loss(unsafe, np.array([0.4, 0.4, 0.6, 0.6]))

    assert 0 <= confident < hesitant


def test_a_check_or_a_model_without_thresholds_is_never_chosen():
    results = [
        result("isolation", 0.99, selectable=False),
        result("untuned", 0.98, tuned=False),
        result("baseline", 0.9),
    ]

    assert choose(results).name == "baseline"
    with pytest.raises(TrainingError, match="no model meets both targets"):
        choose(results[:2])
