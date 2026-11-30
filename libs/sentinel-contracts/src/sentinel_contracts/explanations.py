"""Contracts between the Sentinel Gateway and the explanation service (US-06a).

After the gateway has made and enforced a decision, it sends an ExplainRequest. The
explanation service retrieves the bank policy sections that bear on it and answers
with an Explanation: a plain-English reason that cites those sections by ID, as the
ExplanationEvidence the audit trail stores. An explanation never changes the
decision it explains (ADR-004, ADR-019).

ExplanationEvidence has the fields of the ExplanationEvidence entity in
data/synthetic/models.py. tests/test_contracts_match_schema.py fails if the two
drift apart.
"""

from enum import StrEnum
from typing import Annotated, Self

from pydantic import AwareDatetime, Field, StringConstraints, model_validator

from sentinel_contracts.actions import (
    Contract,
    Decision,
    ReasonCode,
    Summary,
    TaskType,
)
from sentinel_contracts.identifiers import CorrelationId, Sha256, ToolName

SectionId = Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}-\d{1,2}\.\d{1,2}$")]
"""A citable section of a bank policy document, such as RAP-3.3."""

MAX_FINDINGS = 10
MAX_RETRIEVED = 20
MAX_REASON_LENGTH = 800


class ExplainRequest(Contract):
    """A decision the gateway has already made and enforced, to be explained."""

    correlation_id: CorrelationId = Field(description="Decision to explain")
    decision: Decision = Field(
        description="The decision, which the explanation cannot change"
    )
    reason_codes: list[ReasonCode] = Field(
        min_length=1, description="Why the decision was made, most important first"
    )
    summary: Summary = Field(description="The decision's own one-sentence reason")
    findings: list[Summary] = Field(
        default_factory=list,
        max_length=MAX_FINDINGS,
        description="The sentence of every check that objected, most important first",
    )
    tool_name: ToolName = Field(description="Tool the agent asked for")
    task_type: TaskType = Field(description="Task the conversation was started for")

    @model_validator(mode="after")
    def _needs_a_reason_to_explain(self) -> Self:
        if set(self.reason_codes) == {ReasonCode.WITHIN_POLICY}:
            raise ValueError(
                "an action allowed within policy has nothing to explain; "
                "only refused, held or reviewed decisions are explained"
            )
        return self


class ExplanationEvidence(Contract):
    """The stored explanation of one decision and the policy sections it cites."""

    correlation_id: CorrelationId = Field(description="Decision being explained")
    plain_english_reason: str = Field(
        min_length=1,
        max_length=MAX_REASON_LENGTH,
        description="Explanation shown to analysts and approvers",
    )
    evidence_ids: list[SectionId] = Field(
        min_length=1, description="Policy section IDs the explanation cites"
    )
    provider_model_version: str = Field(
        min_length=1, max_length=80, description="LLM provider and model used, or mock"
    )
    generated_at: AwareDatetime = Field(
        description="When the explanation was generated (UTC)"
    )


class ExplanationSource(StrEnum):
    """Where the explanation's words came from."""

    LLM = "llm"
    """Written by the language model, from the retrieved sections, and its citations
    checked against them."""
    FALLBACK = "fallback"
    """The fixed template, used whenever a written explanation cannot be trusted."""


class FallbackReason(StrEnum):
    """Why the fixed template was used instead of the language model's explanation."""

    LLM_NOT_CONFIGURED = "llm_not_configured"
    """No language model is set up, such as a run without a provider key."""
    LLM_UNAVAILABLE = "llm_unavailable"
    """The language model failed, timed out or answered with no text."""
    RETRIEVAL_UNAVAILABLE = "retrieval_unavailable"
    """The policy sections could not be searched."""
    NO_CITATION = "no_citation"
    """The written explanation cited no policy section."""
    CITATION_NOT_RETRIEVED = "citation_not_retrieved"
    """The written explanation cited a section that was not retrieved for it."""


class Explanation(Contract):
    """The explanation service's answer: the evidence, and how it was produced."""

    evidence: ExplanationEvidence
    source: ExplanationSource
    fallback_reason: FallbackReason | None = Field(
        default=None, description="Why the template was used; empty for the LLM's own"
    )
    retrieved: list[SectionId] = Field(
        max_length=MAX_RETRIEVED,
        description="The policy sections retrieved for this decision, best match first",
    )
    corpus_sha256: Sha256 = Field(
        description="Checksum of the policy text retrieved from"
    )

    @model_validator(mode="after")
    def _source_and_reason_agree(self) -> Self:
        if (self.source is ExplanationSource.FALLBACK) != (
            self.fallback_reason is not None
        ):
            raise ValueError("a fallback explanation, and only one, gives its reason")
        if self.source is ExplanationSource.LLM and not set(
            self.evidence.evidence_ids
        ) <= set(self.retrieved):
            raise ValueError("the language model may cite only the sections retrieved")
        return self
