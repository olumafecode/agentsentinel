"""Contracts between the gateway and the explanation service (US-06a)."""

import pytest
from pydantic import ValidationError

from sentinel_contracts import (
    ExplainRequest,
    Explanation,
    ExplanationEvidence,
    ExplanationSource,
    FallbackReason,
)

REQUEST = {
    "correlation_id": "3f2b8c1e-5a7d-4e9b-9c1a-2d4f6a8b0c1e",
    "decision": "HUMAN_REVIEW",
    "reason_codes": ["REFUND_OVER_LIMIT"],
    "summary": "Refunds above 200.00 USD need a person's approval.",
    "tool_name": "issue_refund",
    "task_type": "refund_request",
}
EVIDENCE = {
    "correlation_id": "3f2b8c1e-5a7d-4e9b-9c1a-2d4f6a8b0c1e",
    "plain_english_reason": "The refund was held because it is above the automatic limit [RAP-3.3].",
    "evidence_ids": ["RAP-3.3"],
    "provider_model_version": "groq/openai/gpt-oss-20b",
    "generated_at": "2026-11-30T09:00:00Z",
}


def explanation(**changes):
    fields = {
        "evidence": EVIDENCE,
        "source": "llm",
        "retrieved": ["RAP-3.3", "RAP-4.1"],
        "corpus_sha256": "a" * 64,
        **changes,
    }
    return Explanation.model_validate(fields)


def test_a_decision_to_explain_carries_its_reasons_and_findings():
    request = ExplainRequest.model_validate(
        {**REQUEST, "findings": ["Refunds above 200.00 USD need a person's approval."]}
    )

    assert request.findings == ["Refunds above 200.00 USD need a person's approval."]
    assert ExplainRequest.model_validate(REQUEST).findings == []


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            {"decision": "ALLOW", "reason_codes": ["WITHIN_POLICY"]},
            "nothing to explain",
        ),
        ({"reason_codes": []}, "at least 1 item"),
        ({"findings": ["A finding."] * 11}, "at most 10 items"),
        ({"summary": "x" * 301}, "at most 300 characters"),
    ],
)
def test_a_request_that_is_not_a_decision_to_explain_is_refused(change, message):
    with pytest.raises(ValidationError, match=message):
        ExplainRequest.model_validate({**REQUEST, **change})


def test_an_approved_refund_can_be_explained():
    request = ExplainRequest.model_validate(
        {**REQUEST, "decision": "ALLOW", "reason_codes": ["APPROVED_BY_HUMAN"]}
    )

    assert request.decision.value == "ALLOW"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"evidence_ids": []}, "at least 1 item"),
        ({"evidence_ids": ["RAP 3.3"]}, "String should match pattern"),
        ({"plain_english_reason": "x" * 801}, "at most 800 characters"),
        ({"provider_model_version": "x" * 81}, "at most 80 characters"),
        ({"generated_at": "2026-11-30T09:00:00"}, "timezone"),
    ],
)
def test_evidence_must_cite_a_section_and_fit_the_stored_limits(change, message):
    with pytest.raises(ValidationError, match=message):
        ExplanationEvidence.model_validate({**EVIDENCE, **change})


def test_the_language_model_may_cite_only_what_was_retrieved():
    with pytest.raises(ValidationError, match="only the sections retrieved"):
        explanation(retrieved=["RAP-4.1"])


def test_a_fallback_gives_its_reason_and_may_cite_sections_not_retrieved():
    fallback = explanation(
        source="fallback", fallback_reason="llm_unavailable", retrieved=[]
    )

    assert fallback.source is ExplanationSource.FALLBACK
    assert fallback.fallback_reason is FallbackReason.LLM_UNAVAILABLE


@pytest.mark.parametrize(
    "change",
    [
        {"source": "fallback"},
        {"source": "llm", "fallback_reason": "no_citation"},
    ],
)
def test_the_source_and_the_fallback_reason_must_agree(change):
    with pytest.raises(ValidationError, match="gives its reason"):
        explanation(**change)
