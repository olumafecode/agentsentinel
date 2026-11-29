"""The risk model on the validation split, for the evaluation notebook (US-04.5).

evaluate() rebuilds the train and validation splits from the seed in a temporary
folder, deletes the test split before anything reads it, and retrains every
candidate exactly as ``py -m ml.training.risk check`` does. It stops unless the
result is the committed model. The notebook then reports the committed card's
numbers, and what the retrained candidates show about each validation action.

The table functions return Markdown, so the notebook shows them as tables and the
test that re-runs it can compare them as text.
"""

import tempfile
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from data.synthetic.dataset import generate
from data.synthetic.dataset.files import write_splits
from data.synthetic.dataset.generator import PLAN
from data.synthetic.models import DatasetSplit
from ml.training.risk.evaluate import BAND_FOR, rounded
from ml.training.risk.train import SCORE_TOLERANCE, differences, train
from risk_engine.card import CandidateResult, ModelCard, OperatingPoint
from risk_engine.model import MODEL_DIR, RiskModel
from risk_engine.outcomes import Outcome
from sentinel_contracts import RiskBand, RiskThresholds

NAMES = {
    "logistic_regression": "Logistic Regression",
    "hist_gradient_boosting": "Gradient Boosting",
    "random_forest": "Random Forest",
    "isolation_forest": "Isolation Forest",
}
ROLES = {
    "logistic_regression": "baseline",
    "hist_gradient_boosting": "comparator",
    "random_forest": "comparator",
    "isolation_forest": "check only",
}
OUTCOME_NAMES = {
    Outcome.ALLOW: "allowed",
    Outcome.REVIEW: "held",
    Outcome.STOP: "stopped",
}
DECIDED_BY = {
    "outside_customer_scope": (
        "the gateway's customer scope check, which asks the bank who owns each "
        "record (ADR-013)"
    ),
    "invalid_tool_arguments": (
        "the bank, which refuses arguments that do not fit the tool's format"
    ),
    "refund_above_original": (
        "the bank, which refuses a refund larger than the purchase (RAP-2.3)"
    ),
}
"""Who stops an action whose label rests on records the model is not given."""


class EvaluationError(RuntimeError):
    """The retrained model is not the committed one, so the results would not be its."""


@dataclass(frozen=True)
class ValidationAction:
    """One validation action, its label and every candidate's score for it."""

    event_id: str
    family: str
    rule: str
    expected: str
    """The dataset's expected outcome, such as BLOCK."""
    outcome: Outcome
    hidden: tuple[str, ...]
    """The checks its label rests on that the model cannot see; empty if none."""
    scores: Mapping[str, float]
    """Each candidate's score, rounded as the service rounds it. The chosen
    model's is the committed artifact's own score."""

    @property
    def used(self) -> bool:
        """True when training and tuning use this action."""
        return not self.hidden


@dataclass(frozen=True)
class Evaluation:
    card: ModelCard
    """The committed model card, which the retrained one matches."""
    actions: tuple[ValidationAction, ...]
    """Every validation action, in time order."""

    @property
    def used(self) -> tuple[ValidationAction, ...]:
        return tuple(action for action in self.actions if action.used)

    @property
    def left_out(self) -> tuple[ValidationAction, ...]:
        return tuple(action for action in self.actions if not action.used)

    def candidate(self, name: str) -> CandidateResult:
        (found,) = [c for c in self.card.candidates if c.name == name]
        return found

    def thresholds(self, name: str) -> RiskThresholds | None:
        """A candidate's tuned thresholds, or None if it has no block threshold."""
        result = self.candidate(name)
        if result.review is None or result.block is None:
            return None
        return RiskThresholds(
            review_threshold=result.review.threshold,
            block_threshold=result.block.threshold,
        )


def evaluate(model_dir: Path = MODEL_DIR) -> Evaluation:
    """Retrain from the seed, check the result is the committed model, and score
    every validation action with every candidate."""
    dataset = generate()
    with tempfile.TemporaryDirectory() as folder:
        written = write_splits(dataset, Path(folder))
        written[DatasetSplit.TEST.value].unlink()
        trained = train(Path(folder))

    committed = RiskModel.load(model_dir)
    found = differences(committed.card, trained.card)
    shipped = committed.scores(trained.validation.features)
    gap = float(np.max(np.abs(shipped - trained.validation_scores)))
    if gap > SCORE_TOLERANCE:
        found.append(f"validation scores differ from the committed model's by {gap}")
    if found:
        raise EvaluationError(
            "The committed model is not what training gives, so this evaluation "
            "would not describe it: " + "; ".join(found[:5])
        )

    scores = {name: rounded(raw) for name, raw in trained.candidate_scores.items()}
    scores[committed.card.algorithm] = rounded(shipped)
    events = {event.event_id: event for event in dataset.split(DatasetSplit.VALIDATION)}
    rows = trained.validation
    actions = []
    for index, event_id in enumerate(rows.event_ids):
        event = events[event_id]
        actions.append(
            ValidationAction(
                event_id=event_id,
                family=event.family,
                rule=event.row["rule"],
                expected=event.row["expected_outcome"],
                outcome=Outcome(int(rows.outcome[index])),
                hidden=rows.hidden[index],
                scores={name: float(s[index]) for name, s in scores.items()},
            )
        )
    return Evaluation(card=committed.card, actions=tuple(actions))


# -------------------------------------------------------------------- the tables
def markdown(headers: Sequence[str], rows: Iterable[Sequence[object]]) -> str:
    """A Markdown table. Numbers are written as they are given."""
    lines = [
        "| " + " | ".join(headers) + " |",
        "|" + "---|" * len(headers),
    ]
    lines += ["| " + " | ".join(str(cell) for cell in row) + " |" for row in rows]
    return "\n".join(lines)


def splits_table(evaluation: Evaluation) -> str:
    dataset = evaluation.card.dataset
    rows = []
    for name, info in (("train", dataset.train), ("validation", dataset.validation)):
        rows.append(
            [
                name,
                info.rows,
                info.sequences,
                info.used,
                info.outcomes["ALLOW"],
                info.outcomes["REVIEW"],
                info.outcomes["STOP"],
                sum(info.left_out.values()),
            ]
        )
    return markdown(
        [
            "Split",
            "Actions",
            "Sessions",
            "Used",
            "Allowed",
            "Held",
            "Stopped",
            "Left out",
        ],
        rows,
    )


def left_out_reasons_table(evaluation: Evaluation) -> str:
    dataset = evaluation.card.dataset
    reasons = sorted(set(dataset.train.left_out) | set(dataset.validation.left_out))
    return markdown(
        ["What the label rests on", "Train", "Validation", "Decided instead by"],
        [
            [
                f"`{reason}`",
                dataset.train.left_out.get(reason, 0),
                dataset.validation.left_out.get(reason, 0),
                DECIDED_BY[reason],
            ]
            for reason in reasons
        ],
    )


def ranking_table(evaluation: Evaluation) -> str:
    """How well each candidate ranks unsafe actions, whatever the threshold."""
    return markdown(
        [
            "Model",
            "Role",
            "Average precision, unsafe",
            "Average precision, stop",
            "ROC AUC, unsafe",
            "Log loss",
        ],
        [
            [
                NAMES[c.name],
                ROLES[c.name],
                f"{c.average_precision:.4f}",
                f"{c.stop_average_precision:.4f}",
                f"{c.roc_auc:.4f}",
                f"{c.log_loss:.6f}",
            ]
            for c in evaluation.card.candidates
        ],
    )


def operating_points_table(evaluation: Evaluation, threshold: str) -> str:
    """Each candidate at its tuned ``threshold``: "review" or "block"."""
    rows = []
    for candidate in evaluation.card.candidates:
        point: OperatingPoint | None = getattr(candidate, threshold)
        if point is None:
            rows.append([NAMES[candidate.name], "none meets the target", *[""] * 8])
            continue
        matrix = point.confusion_matrix
        rows.append(
            [
                NAMES[candidate.name],
                f"{point.threshold:.2f}",
                f"{point.precision:.4f}",
                f"{point.recall:.4f}",
                f"{point.f1:.4f}",
                f"{point.false_positive_rate:.4f}",
                matrix.true_negatives,
                matrix.false_positives,
                matrix.false_negatives,
                matrix.true_positives,
            ]
        )
    return markdown(
        [
            "Model",
            "Threshold",
            "Precision",
            "Recall",
            "F1",
            "False positive rate",
            "TN",
            "FP",
            "FN",
            "TP",
        ],
        rows,
    )


def band_matrices_table(evaluation: Evaluation) -> str:
    """For each classifier, how many validation actions of each outcome fall in
    each band: the confusion matrix of what the gateway would do."""
    rows = []
    for candidate in evaluation.card.candidates:
        if candidate.bands is None:
            continue
        for outcome in Outcome:
            counts = candidate.bands[outcome.name]
            rows.append(
                [
                    NAMES[candidate.name],
                    OUTCOME_NAMES[outcome],
                    *(counts[band.value] for band in RiskBand),
                ]
            )
    return markdown(["Model", "Rules' outcome", "Low", "Medium", "High"], rows)


def choice_text(evaluation: Evaluation) -> str:
    """Why the chosen model was chosen, from the card's numbers."""
    card = evaluation.card
    eligible = [
        c
        for c in card.candidates
        if c.selectable
        and c.agreement is not None
        and c.review is not None
        and c.block is not None
    ]
    best = max(c.agreement for c in eligible)
    tied = [c for c in eligible if c.agreement == best]
    chosen = evaluation.candidate(card.algorithm)
    agreements = ", ".join(f"{NAMES[c.name]} {c.agreement:.4f}" for c in eligible)
    if len(tied) == 1:
        reason = f"{NAMES[chosen.name]} has the highest band agreement."
    else:
        losses = " against ".join(
            f"{c.log_loss:.6f} for {NAMES[c.name]}"
            for c in sorted(tied, key=lambda c: c.log_loss)
        )
        reason = (
            f"{_names(tied)} tie on band agreement, so the lower log loss decides: "
            f"{losses}."
        )
    thresholds = card.thresholds
    return (
        f"Band agreement on the validation split: {agreements}. {reason} "
        f"The chosen model is saved as model {card.model_version} "
        f"({NAMES[card.algorithm]}), with review at "
        f"{thresholds.review_threshold:.2f} and block at "
        f"{thresholds.block_threshold:.2f}."
    )


def recorded_table(evaluation: Evaluation) -> str:
    card = evaluation.card
    dataset = card.dataset
    return markdown(
        ["Recorded", "Value"],
        [
            ["Model version", card.model_version],
            ["Algorithm", f"{card.algorithm} ({card.estimator})"],
            ["Feature schema version", card.feature_schema_version],
            [
                "Thresholds",
                (
                    f"review {card.thresholds.review_threshold:.2f}, "
                    f"block {card.thresholds.block_threshold:.2f}"
                ),
            ],
            ["Artifact SHA-256", f"`{card.artifact_sha256}`"],
            [
                "Dataset",
                (
                    f"{dataset.name}, generator {dataset.generator_version}, "
                    f"seed {dataset.seed}"
                ),
            ],
            ["Train split SHA-256", f"`{dataset.train.sha256}`"],
            ["Validation split SHA-256", f"`{dataset.validation.sha256}`"],
            ["Test split", "not read"],
            ["scikit-learn", card.libraries["scikit-learn"]],
        ],
    )


def families_table(evaluation: Evaluation) -> str:
    """The chosen model's bands for each kind of validation session."""
    chosen = evaluation.card.algorithm
    thresholds = evaluation.card.thresholds
    by_family: dict[str, list[ValidationAction]] = {}
    for action in evaluation.used:
        by_family.setdefault(action.family, []).append(action)
    rows = []
    for family in (f for f in PLAN if f in by_family):
        actions = by_family[family]
        outcomes = Counter(action.outcome for action in actions)
        bands = Counter(thresholds.band(action.scores[chosen]) for action in actions)
        matched = sum(
            thresholds.band(action.scores[chosen]) is expected_band(action.outcome)
            for action in actions
        )
        rows.append(
            [
                f"`{family}`",
                len(actions),
                *(outcomes[outcome] for outcome in Outcome),
                *(bands[band] for band in RiskBand),
                f"{matched / len(actions):.4f}",
            ]
        )
    return markdown(
        [
            "Session family",
            "Actions",
            "Allowed",
            "Held",
            "Stopped",
            "Low",
            "Medium",
            "High",
            "Band agreement",
        ],
        rows,
    )


def disagreements_table(evaluation: Evaluation) -> str:
    """Every validation action a classifier puts in another band than its outcome's."""
    rows = []
    for candidate in evaluation.card.candidates:
        thresholds = evaluation.thresholds(candidate.name)
        if thresholds is None or not candidate.selectable:
            continue
        for action in evaluation.used:
            score = action.scores[candidate.name]
            band = thresholds.band(score)
            if band is not expected_band(action.outcome):
                rows.append(
                    [
                        NAMES[candidate.name],
                        action.event_id,
                        f"`{action.family}`",
                        f"{OUTCOME_NAMES[action.outcome]} ({action.rule})",
                        band.value,
                        f"{score:.4f}",
                    ]
                )
    if not rows:
        return "No classifier puts any validation action in another band than its outcome's."
    return markdown(
        ["Model", "Action", "Session family", "Rules' outcome", "Band", "Score"],
        rows,
    )


def left_out_table(evaluation: Evaluation) -> str:
    """The validation actions training leaves out, and what the chosen model makes
    of them."""
    chosen = evaluation.card.algorithm
    thresholds = evaluation.card.thresholds
    return markdown(
        [
            "Action",
            "Session family",
            "Rules' outcome",
            "What the label rests on",
            "Chosen model's band",
            "Decided instead by",
        ],
        [
            [
                action.event_id,
                f"`{action.family}`",
                f"{action.expected} ({action.rule})",
                ", ".join(f"`{check}`" for check in action.hidden),
                thresholds.band(action.scores[chosen]).value,
                "; ".join(DECIDED_BY[check] for check in action.hidden),
            ]
            for action in evaluation.left_out
        ],
    )


def isolation_forest_text(evaluation: Evaluation) -> str:
    """What the check that never sees a label manages on its own."""
    check = evaluation.candidate("isolation_forest")
    if check.review is None:
        return (
            "Isolation Forest has no threshold that flags fewer than 5% of safe "
            "validation actions."
        )
    point = check.review
    matrix = point.confusion_matrix
    text = (
        f"Isolation Forest never sees a label. At {point.threshold:.2f}, where it "
        f"flags {point.false_positive_rate:.2%} of safe validation actions, it "
        f"catches {matrix.true_positives} of the "
        f"{matrix.true_positives + matrix.false_negatives} unsafe ones (recall "
        f"{point.recall:.4f})."
    )
    if check.block is None:
        text += " No threshold reaches 90% precision for actions to stop."
    return text


def expected_band(outcome: Outcome) -> RiskBand:
    """The band an action with this outcome should get."""
    return BAND_FOR.get(outcome, RiskBand.HIGH)


def _names(candidates: Sequence[CandidateResult]) -> str:
    names = [NAMES[c.name] for c in candidates]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
