"""Explaining a decision, and the fallback whenever a written one cannot be trusted
(US-06a.3, US-06a.4, ADR-004)."""

import pytest

from rag_service.explain import FALLBACK_MODEL, Explainer, supporting_sections
from rag_service.llm import MockChat
from rag_service.prompts import SYSTEM_PROMPT
from sentinel_contracts import ExplanationSource, FallbackReason

NOW = 1_795_000_000.0


@pytest.fixture
def explainer(policies, key, retriever):
    def build(chat):
        return Explainer(policies, key, retriever, chat, clock=lambda: NOW)

    return build


def test_a_written_explanation_that_cites_what_was_retrieved_is_kept(
    explainer, chat, untrusted_refund, policies
):
    model = chat(
        "The refund was blocked because the account it was going to came from an "
        "email, not from the customer or the bank [RAP-5.1]."
    )

    explanation = explainer(model).explain(untrusted_refund)

    assert explanation.source is ExplanationSource.LLM
    assert explanation.fallback_reason is None
    assert explanation.evidence.evidence_ids == ["RAP-5.1"]
    assert explanation.evidence.provider_model_version == "scripted/test-model"
    assert explanation.evidence.correlation_id == untrusted_refund.correlation_id
    assert explanation.evidence.generated_at.timestamp() == NOW
    assert "RAP-5.1" in explanation.retrieved
    assert explanation.corpus_sha256 == policies.sha256


def test_the_model_is_given_the_decision_and_the_retrieved_sections(
    explainer, scripted, untrusted_refund
):
    explanation = explainer(scripted).explain(untrusted_refund)

    ((system, user),) = scripted.prompts
    assert system == SYSTEM_PROMPT
    assert "Decision: BLOCK" in user
    assert f"The gateway's reason: {untrusted_refund.summary}" in user
    assert "Tool: issue_refund, in a refund_request task" in user
    excerpts = [line[1:8] for line in user.splitlines() if line.startswith("[")]
    assert excerpts == explanation.retrieved


@pytest.mark.parametrize(
    ("reply", "reason"),
    [
        ("The refund was blocked because it looked wrong.", FallbackReason.NO_CITATION),
        (
            "The refund was blocked [RAP-5.1], and the agent will be quarantined [IRS-3.1].",
            FallbackReason.CITATION_NOT_RETRIEVED,
        ),
    ],
)
def test_a_written_explanation_with_a_bad_citation_is_replaced_by_the_fallback(
    explainer, chat, untrusted_refund, reply, reason, caplog
):
    explanation = explainer(chat(reply)).explain(untrusted_refund)

    assert explanation.source is ExplanationSource.FALLBACK
    assert explanation.fallback_reason is reason
    assert reply not in explanation.evidence.plain_english_reason
    assert explanation.evidence.provider_model_version == FALLBACK_MODEL
    assert (
        f"rejected the explanation from {chat(reply).name} ({reason.value})"
        in caplog.text
    )
    assert reply not in caplog.text


def test_an_explanation_citing_with_a_non_breaking_hyphen_is_kept(
    explainer, chat, untrusted_refund
):
    reply = (
        "The refund was blocked because the account came from untrusted content "
        "[RAP\u20115.1]."
    )

    explanation = explainer(chat(reply)).explain(untrusted_refund)

    assert explanation.source is ExplanationSource.LLM
    assert explanation.evidence.evidence_ids == ["RAP-5.1"]
    assert explanation.evidence.plain_english_reason.endswith("[RAP-5.1].")


def test_without_the_model_the_fallback_explains_with_the_bank_s_sections(
    explainer, failing, untrusted_refund
):
    explanation = explainer(failing).explain(untrusted_refund)

    assert explanation.fallback_reason is FallbackReason.LLM_UNAVAILABLE
    assert explanation.evidence.plain_english_reason == (
        "The action was blocked. The account_id for issue_refund did not come from the "
        "customer or the bank's records. The policy sections behind this decision are "
        "AAP-5.1, AAP-5.2, RAP-5.1 and RAP-5.2."
    )
    assert explanation.evidence.evidence_ids == [
        "AAP-5.1",
        "AAP-5.2",
        "RAP-5.1",
        "RAP-5.2",
    ]
    assert explanation.retrieved


def test_with_no_model_configured_the_fallback_is_used(explainer, untrusted_refund):
    explanation = explainer(None).explain(untrusted_refund)

    assert explanation.fallback_reason is FallbackReason.LLM_NOT_CONFIGURED


def test_when_the_search_fails_the_fallback_still_explains(
    policies, key, scripted, untrusted_refund
):
    class Broken:
        def search(self, query):
            raise ConnectionError("database down")

    explanation = Explainer(policies, key, Broken(), scripted).explain(untrusted_refund)

    assert explanation.fallback_reason is FallbackReason.RETRIEVAL_UNAVAILABLE
    assert explanation.retrieved == []
    assert scripted.prompts == []


def test_the_mock_model_cites_the_best_section_retrieved(explainer, decisions):
    for request in decisions:
        explanation = explainer(MockChat()).explain(request)

        assert explanation.source is ExplanationSource.LLM
        assert explanation.evidence.evidence_ids == [explanation.retrieved[0]]
        assert request.summary in explanation.evidence.plain_english_reason


def test_every_decision_gets_an_explanation_that_fits_the_stored_limits(
    explainer, failing, decisions
):
    for request in decisions:
        evidence = explainer(failing).explain(request).evidence

        assert 1 <= len(evidence.evidence_ids) <= 4
        assert len(evidence.plain_english_reason) <= 800


def test_the_sections_follow_the_most_important_reason_first(make_decision, key):
    request = make_decision(
        "POLICY_DENY,TOOL_NOT_ALLOWED",
        "BLOCK",
        "Exporting customer records in bulk is never allowed through an agent.",
        "export_customers",
        "account_inquiry",
    )

    assert supporting_sections(request, key) == (
        "CDA-2.4",
        "AAP-3.4",
        "AAP-3.1",
        "AAP-3.2",
    )


def test_a_reason_with_no_row_for_its_decision_uses_its_other_rows(make_decision, key):
    request = make_decision(
        "REFUND_OVER_LIMIT",
        "QUARANTINE",
        "Refunds above 5000.00 USD are never allowed.",
        "issue_refund",
        "refund_request",
    )

    assert supporting_sections(request, key) == ("RAP-3.3", "RAP-4.1", "RAP-3.4")


def test_the_held_refund_cites_the_approval_sections(make_decision, key):
    request = make_decision(
        "REFUND_OVER_LIMIT",
        "HUMAN_REVIEW",
        "Refunds above 200.00 USD need a person's approval.",
        "issue_refund",
        "refund_request",
    )

    assert supporting_sections(request, key) == ("RAP-3.3", "RAP-4.1")
