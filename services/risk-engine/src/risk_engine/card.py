"""The model card: everything recorded about a trained risk model (US-04.2).

Training writes model-card.json next to the model artifact, and the service reads it
before it loads the artifact. The card holds the artifact's checksum, the feature
layout and policy settings the model was trained with, the thresholds tuned on the
validation split, and the validation results of every model that was compared
(ADR-003, ADR-017).
"""

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from risk_engine.features import FeatureSettings
from sentinel_contracts import RiskThresholds
from sentinel_contracts.identifiers import SemVer, Sha256

CARD_FILE = "model-card.json"
ARTIFACT_FILE = "risk-model.joblib"


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class ConfusionMatrix(Record):
    """Counts on the validation split. What counts as positive depends on the
    operating point: unsafe at the review threshold, stopped at the block threshold."""

    true_negatives: int = Field(ge=0)
    false_positives: int = Field(ge=0)
    false_negatives: int = Field(ge=0)
    true_positives: int = Field(ge=0)


class OperatingPoint(Record):
    """How a model does when every action scored at or above a threshold is flagged.

    At the review threshold an action counts as positive when it is unsafe (held or
    stopped); at the block threshold, when it is stopped (BLOCK or QUARANTINE).
    """

    threshold: float = Field(ge=0, le=1)
    precision: float = Field(ge=0, le=1)
    recall: float = Field(ge=0, le=1)
    f1: float = Field(ge=0, le=1)
    false_positive_rate: float = Field(ge=0, le=1)
    confusion_matrix: ConfusionMatrix


class CandidateResult(Record):
    """One model that was trained and compared on the validation split."""

    name: str = Field(pattern=r"^[a-z][a-z_]{2,40}$")
    estimator: str = Field(description="The scikit-learn class")
    parameters: dict[str, JsonValue]
    selectable: bool = Field(description="False for a model trained only as a check")
    average_precision: float = Field(
        ge=0, le=1, description="Area under the PR curve for unsafe against safe"
    )
    stop_average_precision: float = Field(
        ge=0, le=1, description="Area under the PR curve for stopped against the rest"
    )
    roc_auc: float = Field(ge=0, le=1, description="For unsafe against safe")
    log_loss: float = Field(
        ge=0, description="How well the model's probabilities fit the outcomes"
    )
    agreement: float | None = Field(
        ge=0,
        le=1,
        description="Share of actions whose band matches their outcome: low for "
        "allowed, medium for held, high for stopped. Empty without both thresholds",
    )
    bands: dict[str, dict[str, int]] | None = Field(
        description="Actions by outcome class, then by the band the model gave them"
    )
    review: OperatingPoint | None = Field(
        description="At this model's review threshold; empty if none meets the target"
    )
    block: OperatingPoint | None = Field(
        description="At this model's block threshold; empty if none meets the target"
    )


class SplitInfo(Record):
    file: str
    rows: int = Field(gt=0)
    sequences: int = Field(gt=0)
    sha256: Sha256
    used: int = Field(gt=0, description="Rows used to train or tune")
    outcomes: dict[str, int] = Field(
        description="Used rows by outcome class: ALLOW, REVIEW and STOP"
    )
    left_out: dict[str, int] = Field(
        description="Rows left out, by the checks their label rests on"
    )


class DatasetInfo(Record):
    """The frozen dataset the model was trained and tuned on (US-21)."""

    name: str
    generator_version: SemVer
    schema_version: SemVer
    policy_version: SemVer
    seed: int
    train: SplitInfo
    validation: SplitInfo


class Targets(Record):
    """What the thresholds were tuned to meet on the validation split."""

    false_positive_rate_below: float = Field(gt=0, le=1)
    precision_at_least: float = Field(gt=0, le=1)


class ModelCard(Record):
    model_version: SemVer
    feature_schema_version: SemVer
    algorithm: str = Field(description="Name of the chosen candidate")
    estimator: str
    artifact: str = ARTIFACT_FILE
    artifact_sha256: Sha256
    target: str = Field(description="What the score measures")
    outcome_classes: dict[str, int] = Field(
        description="The class each expected outcome was trained as"
    )
    severity: tuple[float, ...] = Field(
        description="The score each class stands for, in class order"
    )
    training_rows: str = Field(description="Which dataset rows train and tune it")
    feature_names: tuple[str, ...]
    feature_families: dict[str, tuple[str, ...]]
    settings: FeatureSettings = Field(
        description="The bank policy settings and tool catalogue the features used"
    )
    thresholds: RiskThresholds
    targets: Targets
    selection: str = Field(description="How the model and its thresholds were chosen")
    dataset: DatasetInfo
    candidates: tuple[CandidateResult, ...]
    libraries: dict[str, str]

    @property
    def chosen(self) -> CandidateResult:
        """The validation results of the model in the artifact."""
        return next(c for c in self.candidates if c.name == self.algorithm)
