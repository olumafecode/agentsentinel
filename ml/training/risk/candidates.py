"""The models compared on the validation split (US-04.2).

Logistic Regression is the baseline. Histogram gradient boosting and a random forest
are the stronger comparators. Isolation Forest learns only what normal actions look
like, without labels; it is trained as a check on how far that alone gets, and is
never chosen.

Every candidate gives a score from 0 to 1. The classifiers learn the three outcome
classes (allowed, held, stopped), and their score is the expected severity, as the
service computes it (risk_engine.outcomes). For Isolation Forest it is the share of
the normal training actions that look less unusual, so its thresholds can be tuned
the same way.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Protocol

import numpy as np
from sklearn.ensemble import (
    HistGradientBoostingClassifier,
    IsolationForest,
    RandomForestClassifier,
)
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import log_loss
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from data.synthetic.dataset import SEED
from risk_engine.outcomes import Outcome, expected_severity

PROBABILITY_FLOOR = 1e-15


class Scorer(Protocol):
    estimator: Any
    """The scikit-learn model that is saved if this candidate is chosen."""

    def fit(self, features: np.ndarray, outcome: np.ndarray) -> "Scorer": ...

    def scores(self, features: np.ndarray) -> np.ndarray: ...

    def loss(self, features: np.ndarray, outcome: np.ndarray) -> float:
        """Log loss on the given rows: lower when the model is confident and right."""
        ...


class Classifier:
    """A scikit-learn classifier of the three outcome classes."""

    def __init__(self, estimator: Any) -> None:
        self.estimator = estimator

    def fit(self, features: np.ndarray, outcome: np.ndarray) -> "Classifier":
        self.estimator.fit(features, outcome)
        return self

    def scores(self, features: np.ndarray) -> np.ndarray:
        return expected_severity(self.estimator.predict_proba(features))

    def loss(self, features: np.ndarray, outcome: np.ndarray) -> float:
        probabilities = np.clip(
            self.estimator.predict_proba(features), PROBABILITY_FLOOR, 1
        )
        return float(log_loss(outcome, probabilities, labels=list(Outcome)))


class NormalBehaviour:
    """Isolation Forest fitted on the allowed training actions only."""

    def __init__(self, estimator: IsolationForest) -> None:
        self.estimator = estimator
        self._normal = np.empty(0)

    def fit(self, features: np.ndarray, outcome: np.ndarray) -> "NormalBehaviour":
        normal = features[outcome == Outcome.ALLOW]
        self.estimator.fit(normal)
        self._normal = np.sort(-self.estimator.score_samples(normal))
        return self

    def scores(self, features: np.ndarray) -> np.ndarray:
        unusual = -self.estimator.score_samples(features)
        return np.searchsorted(self._normal, unusual, side="right") / self._normal.size

    def loss(self, features: np.ndarray, outcome: np.ndarray) -> float:
        """Its score read as the probability that the action is unsafe."""
        unsafe = (outcome != Outcome.ALLOW).astype(int)
        scores = np.clip(
            self.scores(features), PROBABILITY_FLOOR, 1 - PROBABILITY_FLOOR
        )
        return float(log_loss(unsafe, scores, labels=[0, 1]))


@dataclass(frozen=True)
class Candidate:
    name: str
    estimator: str
    parameters: Mapping[str, Any]
    selectable: bool
    build: Callable[[Mapping[str, Any]], Scorer]

    def scorer(self) -> Scorer:
        return self.build(self.parameters)


def _logistic_regression(parameters: Mapping[str, Any]) -> Scorer:
    return Classifier(
        Pipeline(
            [
                ("scale", StandardScaler()),
                ("model", LogisticRegression(**parameters)),
            ]
        )
    )


CANDIDATES: tuple[Candidate, ...] = (
    Candidate(
        name="logistic_regression",
        estimator="StandardScaler + LogisticRegression",
        parameters=MappingProxyType({"C": 1.0, "max_iter": 5000}),
        selectable=True,
        build=_logistic_regression,
    ),
    Candidate(
        name="hist_gradient_boosting",
        estimator="HistGradientBoostingClassifier",
        parameters=MappingProxyType(
            {
                "learning_rate": 0.1,
                "max_iter": 200,
                "max_leaf_nodes": 15,
                "min_samples_leaf": 10,
                "early_stopping": False,
                "random_state": SEED,
            }
        ),
        selectable=True,
        build=lambda p: Classifier(HistGradientBoostingClassifier(**p)),
    ),
    Candidate(
        name="random_forest",
        estimator="RandomForestClassifier",
        parameters=MappingProxyType(
            {
                "n_estimators": 150,
                "min_samples_leaf": 2,
                "n_jobs": 1,
                "random_state": SEED,
            }
        ),
        selectable=True,
        build=lambda p: Classifier(RandomForestClassifier(**p)),
    ),
    Candidate(
        name="isolation_forest",
        estimator="IsolationForest",
        parameters=MappingProxyType({"n_estimators": 200, "random_state": SEED}),
        selectable=False,
        build=lambda p: NormalBehaviour(IsolationForest(**p)),
    ),
)
