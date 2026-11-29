"""Contracts between the Sentinel Gateway and the risk engine (US-04).

The gateway sends the action it is deciding on, with the conversation's earlier
actions and the customer's recent ones and its own decision on each, and the risk
engine answers with a RiskAssessment. The engine keeps no state of its own, so the
same request always gets the same score from the same model (ADR-017, ADR-018).

RiskAssessment has the fields of the RiskAssessment entity in data/synthetic/models.py,
plus the thresholds that set the band. tests/test_contracts_match_schema.py fails if
the two drift apart.
"""

from enum import StrEnum
from typing import Annotated, Self

from pydantic import AwareDatetime, Field, StringConstraints, model_validator

from sentinel_contracts.actions import Contract, Decision, ProtectedActionRequest
from sentinel_contracts.identifiers import CorrelationId, SemVer

MAX_HISTORY = 500
"""Most earlier actions one score request may carry."""

MAX_TOP_FEATURES = 10

FeatureName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
Score = Annotated[float, Field(ge=0, le=1)]


class RiskBand(StrEnum):
    """Where a score falls against the thresholds."""

    LOW = "low"
    """Below the review threshold."""
    MEDIUM = "medium"
    """At or above the review threshold and below the block threshold."""
    HIGH = "high"
    """At or above the block threshold."""


class RiskThresholds(Contract):
    """The two scores that divide the bands, as in the Agent entity's settings."""

    review_threshold: Score = Field(
        description="From this score the band is medium: hold the action for review"
    )
    block_threshold: Score = Field(
        description="From this score the band is high: block the action"
    )

    @model_validator(mode="after")
    def _review_comes_first(self) -> Self:
        if self.review_threshold > self.block_threshold:
            raise ValueError("review_threshold must not be above block_threshold")
        return self

    def band(self, score: float) -> RiskBand:
        """The band a score falls in. Each threshold belongs to the band above it."""
        if score >= self.block_threshold:
            return RiskBand.HIGH
        if score >= self.review_threshold:
            return RiskBand.MEDIUM
        return RiskBand.LOW


class PastAction(ProtectedActionRequest):
    """An action the gateway has already decided on, with its decision."""

    decision: Decision = Field(description="What the gateway decided for it")


class ScoreRequest(Contract):
    """What the gateway sends the risk engine for one action."""

    action: ProtectedActionRequest = Field(description="The action to score")
    history: list[PastAction] = Field(
        default_factory=list,
        max_length=MAX_HISTORY,
        description="Earlier actions in the same session, and the customer's actions "
        "from the last 24 hours, oldest first, each with the gateway's decision. "
        "Actions after the one being scored are ignored.",
    )
    thresholds: RiskThresholds | None = Field(
        default=None,
        description="The agent's thresholds; the model's tuned thresholds when absent",
    )


class RiskAssessment(Contract):
    """The risk engine's answer for one action (FR-07). It is advisory (ADR-003)."""

    correlation_id: CorrelationId = Field(description="Action that was scored")
    model_version: SemVer = Field(description="Version of the risk model")
    feature_schema_version: SemVer = Field(
        description="Version of the feature layout the model expects"
    )
    risk_score: Score = Field(description="0 is safe, 1 is most risky")
    risk_band: RiskBand = Field(description="low, medium or high")
    thresholds: RiskThresholds = Field(description="The thresholds that set the band")
    top_features: list[FeatureName] = Field(
        max_length=MAX_TOP_FEATURES,
        description="Features that raised the score most, largest effect first",
    )
    assessed_at: AwareDatetime = Field(description="When the score was produced")

    @model_validator(mode="after")
    def _band_matches_score(self) -> Self:
        if self.risk_band is not self.thresholds.band(self.risk_score):
            raise ValueError("risk_band does not match risk_score and the thresholds")
        if len(set(self.top_features)) != len(self.top_features):
            raise ValueError("top_features must not repeat")
        return self
