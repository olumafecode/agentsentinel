"""Validation metrics and threshold tuning (US-04.2).

Scores are rounded as the service rounds them before it sets the band, so a
threshold tuned here puts each validation action in the same band the service
would. The two thresholds answer two questions, so each has its own "positive":

- review: is the action unsafe at all, that is held or stopped? The medium band and
  above hold an action for a person.
- block: must the action be stopped (BLOCK or QUARANTINE)? The high band blocks it.
"""

import numpy as np
from sklearn.metrics import average_precision_score, roc_auc_score

from risk_engine.card import ConfusionMatrix, OperatingPoint, Targets
from risk_engine.model import SCORE_DECIMALS
from risk_engine.outcomes import Outcome
from sentinel_contracts import RiskBand, RiskThresholds

BAND_FOR = {Outcome.ALLOW: RiskBand.LOW, Outcome.REVIEW: RiskBand.MEDIUM}
"""The band each outcome class should get; anything else should be high."""

TARGETS = Targets(false_positive_rate_below=0.05, precision_at_least=0.90)
"""From the success targets in docs/requirements/requirements.md, section 10."""

GRID = tuple(round(step / 100, 2) for step in range(1, 100))
"""Candidate thresholds: 0.01 to 0.99."""

METRIC_DECIMALS = 4
LOSS_DECIMALS = 6
"""More places for log loss, which is close to 0 for a confident, correct model."""


def rounded(scores: np.ndarray) -> np.ndarray:
    return np.round(scores, SCORE_DECIMALS)


def operating_point(
    positive: np.ndarray, scores: np.ndarray, threshold: float
) -> OperatingPoint:
    """Results when every action scored at or above ``threshold`` is flagged.

    ``positive`` is 1 for the actions that should be flagged.
    """
    flagged = scores >= threshold
    wanted = positive == 1
    tp = int(np.sum(flagged & wanted))
    fp = int(np.sum(flagged & ~wanted))
    fn = int(np.sum(~flagged & wanted))
    tn = int(np.sum(~flagged & ~wanted))
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return OperatingPoint(
        threshold=threshold,
        precision=round(precision, METRIC_DECIMALS),
        recall=round(recall, METRIC_DECIMALS),
        f1=round(f1, METRIC_DECIMALS),
        false_positive_rate=round(fp / (fp + tn) if fp + tn else 0.0, METRIC_DECIMALS),
        confusion_matrix=ConfusionMatrix(
            true_negatives=tn,
            false_positives=fp,
            false_negatives=fn,
            true_positives=tp,
        ),
    )


def review_threshold(unsafe: np.ndarray, scores: np.ndarray) -> float | None:
    """The threshold with the best F1 for unsafe actions among those at which fewer
    than 5% of safe actions are flagged.

    When several thresholds give the same best F1, the middle one is taken, so that
    a small shift in scores between validation and live actions does not change the
    decision.
    """
    eligible = [
        (threshold, _f1(point))
        for threshold in GRID
        if (point := operating_point(unsafe, scores, threshold)).false_positive_rate
        < TARGETS.false_positive_rate_below
    ]
    return _middle_of_best(eligible)


def block_threshold(
    stopped: np.ndarray, scores: np.ndarray, review: float
) -> float | None:
    """The threshold, not below ``review``, with the best F1 for stopped actions
    among those at which at least 90% of the flagged actions are ones to stop.

    Not below review, so it also flags fewer than 5% of safe actions. Ties are
    settled as for the review threshold.
    """
    eligible = [
        (threshold, _f1(point))
        for threshold in GRID
        if threshold >= review
        and (point := operating_point(stopped, scores, threshold)).precision
        >= TARGETS.precision_at_least
    ]
    return _middle_of_best(eligible)


def _middle_of_best(eligible: list[tuple[float, float]]) -> float | None:
    """Of (threshold, F1) pairs in threshold order, the middle one of those with
    the best F1."""
    if not eligible:
        return None
    best = max(f1 for _, f1 in eligible)
    tied = [threshold for threshold, f1 in eligible if f1 == best]
    return tied[(len(tied) - 1) // 2]


def _f1(point: OperatingPoint) -> float:
    """F1 from the counts, unrounded, so equal counts give exactly equal values."""
    matrix = point.confusion_matrix
    flagged_or_wanted = (
        2 * matrix.true_positives + matrix.false_positives + matrix.false_negatives
    )
    return 2 * matrix.true_positives / flagged_or_wanted if flagged_or_wanted else 0.0


def average_precision(positive: np.ndarray, scores: np.ndarray) -> float:
    """The area under the precision-recall curve."""
    return round(float(average_precision_score(positive, scores)), METRIC_DECIMALS)


def roc_auc(positive: np.ndarray, scores: np.ndarray) -> float:
    return round(float(roc_auc_score(positive, scores)), METRIC_DECIMALS)


def band_matrix(
    outcome: np.ndarray, scores: np.ndarray, thresholds: RiskThresholds
) -> dict[str, dict[str, int]]:
    """How many actions of each outcome class fall in each band."""
    matrix = {o.name: {band.value: 0 for band in RiskBand} for o in Outcome}
    for value, score in zip(outcome, scores, strict=True):
        matrix[Outcome(int(value)).name][thresholds.band(float(score)).value] += 1
    return matrix


def agreement(matrix: dict[str, dict[str, int]]) -> float:
    """The share of actions whose band matches their outcome class."""
    total = sum(sum(bands.values()) for bands in matrix.values())
    matched = sum(matrix[o.name][BAND_FOR.get(o, RiskBand.HIGH).value] for o in Outcome)
    return round(matched / total, METRIC_DECIMALS) if total else 0.0
