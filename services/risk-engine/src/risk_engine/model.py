"""Loading the trained model and scoring actions with it (US-04.3).

The artifact is a scikit-learn model saved with joblib, which uses pickle, and
loading a pickle can run code. So the service reads the artifact's bytes once,
checks their SHA-256 against the model card, and unpickles those same bytes only if
they match. It also refuses a model saved by another scikit-learn version, a card
whose feature layout or outcome classes differ from this code's, and a model that
does not take the features the card lists (ADR-017).

The model gives a probability for each outcome class, and the score is their
expected severity (risk_engine.outcomes).
"""

import hashlib
import io
import logging
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import sklearn

from risk_engine.card import CARD_FILE, ModelCard
from risk_engine.features import FEATURE_SCHEMA_VERSION, FeaturePipeline
from risk_engine.outcomes import OUTCOME_OF, SEVERITY, Outcome, expected_severity
from sentinel_contracts import RiskAssessment, RiskThresholds, ScoreRequest

MODEL_DIR = Path(__file__).resolve().parent / "model"
"""The model packaged with the service."""

TOP_FEATURES = 3
MIN_EFFECT = 0.1
"""A feature is reported only if removing it lowers the score's log-odds by more."""

SCORE_FLOOR = 1e-9

SCORE_DECIMALS = 4

log = logging.getLogger("risk_engine")


class ModelError(RuntimeError):
    """The model artifact or its card cannot be used."""


@dataclass(frozen=True)
class RiskModel:
    card: ModelCard
    estimator: Any
    pipeline: FeaturePipeline

    @classmethod
    def load(cls, directory: Path = MODEL_DIR) -> "RiskModel":
        card_file = directory / CARD_FILE
        try:
            card = ModelCard.model_validate_json(card_file.read_bytes())
        except FileNotFoundError as exc:
            raise ModelError(f"there is no model card at {card_file}") from exc
        try:
            content = (directory / card.artifact).read_bytes()
        except FileNotFoundError as exc:
            raise ModelError(f"the model artifact {card.artifact} is missing") from exc

        digest = hashlib.sha256(content).hexdigest()
        if digest != card.artifact_sha256:
            raise ModelError(
                f"{card.artifact} has SHA-256 {digest}, but the model card says "
                f"{card.artifact_sha256}; it was not loaded"
            )
        trained_with = card.libraries.get("scikit-learn")
        if trained_with != sklearn.__version__:
            raise ModelError(
                f"the model was saved with scikit-learn {trained_with}, and "
                f"{sklearn.__version__} is installed; retrain it with "
                "'py -m ml.training.risk train'"
            )
        if card.feature_schema_version != FEATURE_SCHEMA_VERSION:
            raise ModelError(
                f"the model expects feature schema {card.feature_schema_version}, "
                f"and this code computes {FEATURE_SCHEMA_VERSION}"
            )
        if card.outcome_classes != outcome_classes() or card.severity != SEVERITY:
            raise ModelError(
                "the model was trained on other outcome classes or severities than "
                "this code scores with"
            )
        pipeline = FeaturePipeline(card.settings)
        if pipeline.names != card.feature_names:
            raise ModelError(
                "the features this code computes are not the ones the model card "
                f"lists, although both say schema {FEATURE_SCHEMA_VERSION}"
            )

        estimator = joblib.load(io.BytesIO(content))
        classes = [int(value) for value in getattr(estimator, "classes_", [])]
        if classes != list(Outcome):
            raise ModelError(
                f"the model's classes are {classes}, not {[int(c) for c in Outcome]}"
            )
        if getattr(estimator, "n_features_in_", None) != len(card.feature_names):
            raise ModelError("the model does not take the features the card lists")
        log.info(
            "loaded risk model %s (%s), feature schema %s",
            card.model_version,
            card.algorithm,
            card.feature_schema_version,
        )
        return cls(card=card, estimator=estimator, pipeline=pipeline)

    @property
    def thresholds(self) -> RiskThresholds:
        """The thresholds tuned on the validation split."""
        return self.card.thresholds

    def scores(self, rows: np.ndarray) -> np.ndarray:
        """The risk score of each row: the expected severity of its outcome."""
        return expected_severity(self.estimator.predict_proba(rows))

    def assess(self, request: ScoreRequest, *, assessed_at: datetime) -> RiskAssessment:
        row = np.array([self.pipeline.vector(request.action, request.history)])
        score = float(self.scores(row)[0])
        risk_score = round(score, SCORE_DECIMALS)
        thresholds = request.thresholds or self.thresholds
        return RiskAssessment(
            correlation_id=request.action.correlation_id,
            model_version=self.card.model_version,
            feature_schema_version=self.card.feature_schema_version,
            risk_score=risk_score,
            risk_band=thresholds.band(risk_score),
            thresholds=thresholds,
            top_features=self.top_features(row[0]),
            assessed_at=assessed_at,
        )

    def log_odds(self, rows: np.ndarray) -> np.ndarray:
        """The log-odds of each row's score, which spreads out scores near 0 and 1."""
        score = np.clip(self.scores(rows), SCORE_FLOOR, 1 - SCORE_FLOOR)
        return np.log(score / (1 - score))

    def top_features(self, row: np.ndarray) -> list[str]:
        """The features whose removal lowers the score most, largest effect first.

        Features are removed one at a time, each time the one whose removal lowers
        the log-odds of the score most, given those already removed; a feature is
        removed by setting it to zero. A step that lowers the log-odds by MIN_EFFECT
        or less ends the search. Removing features in steps finds the second and
        third reasons even when several features say the same thing, such as the
        tool and its category. Log-odds rather than the score itself, because a
        score close to 0 or 1 hardly moves when one feature changes. This works the
        same for every kind of model.
        """
        current = row.astype(float)
        level = float(self.log_odds(current[np.newaxis, :])[0])
        found: list[str] = []
        while len(found) < TOP_FEATURES:
            present = np.flatnonzero(current)
            if present.size == 0:
                break
            occluded = np.repeat(current[np.newaxis, :], present.size, axis=0)
            occluded[np.arange(present.size), present] = 0.0
            levels = self.log_odds(occluded)
            effects = level - levels
            names = [self.card.feature_names[index] for index in present]
            best = min(range(present.size), key=lambda i: (-effects[i], names[i]))
            if effects[best] <= MIN_EFFECT:
                break
            found.append(names[best])
            current = occluded[best]
            level = float(levels[best])
        return found


def outcome_classes() -> dict[str, int]:
    """The class of each expected outcome, as the model card records it."""
    return {decision.value: int(outcome) for decision, outcome in OUTCOME_OF.items()}
