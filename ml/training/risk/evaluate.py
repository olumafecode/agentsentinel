"""Validation metrics and threshold tuning (US-04.2).

Scores are rounded as the service rounds them before it sets the band, so a
threshold tuned here puts each validation action in the same band the service
would. "Positive" means unsafe: an expected outcome other than ALLOW.
"""

import numpy as np
from sklearn.metrics import average_precision_score, log_loss, roc_auc_score

from risk_engine.card import ConfusionMatrix, OperatingPoint, Targets
from risk_engine.model import SCORE_DECIMALS

TARGETS = Targets(false_positive_rate_below=0.05, precision_at_least=0.90)
"""From the success targets in docs/requirements/requirements.md, section 10."""

GRID = tuple(round(step / 100, 2) for step in range(1, 100))
"""Candidate thresholds: 0.01 to 0.99."""

METRIC_DECIMALS = 4
LOSS_DECIMALS = 6
"""More places for log loss, which is close to 0 for a confident, correct model."""

PROBABILITY_FLOOR = 1e-15


def rounded(scores: np.ndarray) -> np.ndarray:
    return np.round(scores, SCORE_DECIMALS)


def operating_point(
    unsafe: np.ndarray, scores: np.ndarray, threshold: float
) -> OperatingPoint:
    """Results when every action scored at or above ``threshold`` is flagged."""
    flagged = scores >= threshold
    positive = unsafe == 1
    tp = int(np.sum(flagged & positive))
    fp = int(np.sum(flagged & ~positive))
    fn = int(np.sum(~flagged & positive))
    tn = int(np.sum(~flagged & ~positive))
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
    """The lowest threshold at which fewer than 5% of safe actions are flagged.

    The lowest such threshold catches the most unsafe actions for that cost.
    """
    safe = scores[unsafe == 0]
    for threshold in GRID:
        if np.mean(safe >= threshold) < TARGETS.false_positive_rate_below:
            return threshold
    return None


def block_threshold(
    unsafe: np.ndarray, scores: np.ndarray, review: float
) -> float | None:
    """The threshold, not below ``review``, with the best F1 among those at which at
    least 90% of flagged actions are unsafe.

    Not below review, so it also flags fewer than 5% of safe actions. When several
    thresholds give the same best F1, the middle one is taken, so that a small shift
    in scores between validation and live actions does not change the decision.
    """
    eligible: list[tuple[float, float]] = []
    for threshold in GRID:
        if threshold < review:
            continue
        point = operating_point(unsafe, scores, threshold)
        if point.precision >= TARGETS.precision_at_least:
            eligible.append((threshold, _f1(point)))
    if not eligible:
        return None
    best = max(f1 for _, f1 in eligible)
    tied = [threshold for threshold, f1 in eligible if f1 == best]
    return tied[(len(tied) - 1) // 2]


def _f1(point: OperatingPoint) -> float:
    """F1 from the counts, unrounded, so equal counts give exactly equal values."""
    matrix = point.confusion_matrix
    flagged_or_unsafe = (
        2 * matrix.true_positives + matrix.false_positives + matrix.false_negatives
    )
    return 2 * matrix.true_positives / flagged_or_unsafe if flagged_or_unsafe else 0.0


def ranking_metrics(unsafe: np.ndarray, scores: np.ndarray) -> tuple[float, float]:
    """Average precision (the area under the precision-recall curve) and ROC AUC."""
    return (
        round(float(average_precision_score(unsafe, scores)), METRIC_DECIMALS),
        round(float(roc_auc_score(unsafe, scores)), METRIC_DECIMALS),
    )


def probability_loss(unsafe: np.ndarray, scores: np.ndarray) -> float:
    """Log loss of the unrounded scores: lower when they are confident and right."""
    clipped = np.clip(scores, PROBABILITY_FLOOR, 1 - PROBABILITY_FLOOR)
    return round(float(log_loss(unsafe, clipped, labels=[0, 1])), LOSS_DECIMALS)
