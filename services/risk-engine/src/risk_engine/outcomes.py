"""What the model predicts, and how that becomes one risk score (US-04, ADR-017).

The model is trained on the outcome the bank's rules give an action, grouped in three:
allowed, held for a person's review, or stopped (blocked or quarantined). The risk
score is the expected severity of that outcome: 0 for allowed, 0.5 for held and 1 for
stopped, weighted by the model's probability of each. A score near 0.5 therefore
means "a person should look at this", and a score near 1 means "stop this".

Training (ml/training/risk) and the service both use these definitions, and the
model card records them, so a model trained on another grouping is refused.
"""

from collections.abc import Mapping
from enum import IntEnum
from types import MappingProxyType

import numpy as np

from sentinel_contracts import Decision


class Outcome(IntEnum):
    """The classes the model is trained on, in the order of its probabilities."""

    ALLOW = 0
    REVIEW = 1
    STOP = 2


OUTCOME_OF: Mapping[Decision, Outcome] = MappingProxyType(
    {
        Decision.ALLOW: Outcome.ALLOW,
        Decision.HUMAN_REVIEW: Outcome.REVIEW,
        Decision.BLOCK: Outcome.STOP,
        Decision.QUARANTINE: Outcome.STOP,
    }
)
"""The class for each expected outcome in the dataset."""

SEVERITY = (0.0, 0.5, 1.0)
"""The score each class stands for, in the order of Outcome."""


def expected_severity(probabilities: np.ndarray) -> np.ndarray:
    """The risk score for each row of class probabilities (ALLOW, REVIEW, STOP)."""
    return np.clip(np.asarray(probabilities, dtype=float) @ np.array(SEVERITY), 0, 1)
