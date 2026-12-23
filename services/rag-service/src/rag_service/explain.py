"""Explaining one decision (US-06a.3, US-06a.4, ADR-004, ADR-019).

1. Retrieve the policy sections that bear on the decision.
2. Ask the language model to explain the decision from them, citing them by ID.
3. Check the citations against the sections retrieved. A written explanation that
   cites none, or cites one that was not retrieved, is rejected.
4. Whenever a written explanation cannot be trusted, or there is none, use the
   fixed fallback instead: the decision's own sentence and the sections that the
   bank's table of supporting sections names for its reason codes.

Nothing here can change the decision: the explanation is written after the decision
was enforced, and the gateway only stores it.
"""

import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime

from rag_service import citations
from rag_service.corpus import AnswerKey, Corpus
from rag_service.llm import ChatModel, LLMUnavailable
from rag_service.prompts import SYSTEM_PROMPT, user_prompt
from rag_service.retrieval import DECISION_WORDS, Retriever, query_for
from sentinel_contracts import (
    ExplainRequest,
    Explanation,
    ExplanationEvidence,
    ExplanationSource,
    FallbackReason,
)
from sentinel_telemetry import span

FALLBACK_MODEL = "fallback-1.0"
MAX_FALLBACK_SECTIONS = 4

log = logging.getLogger("rag_service")


class Explainer:
    def __init__(
        self,
        corpus: Corpus,
        key: AnswerKey,
        retriever: Retriever,
        chat: ChatModel | None,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._corpus = corpus
        self._key = key
        self._retriever = retriever
        self._chat = chat
        self._clock = clock

    def explain(self, request: ExplainRequest) -> Explanation:
        started = time.perf_counter()
        explanation = self._explain(request)
        log.info(
            "explained %s: %s%s, cited %s in %.2f s",
            request.correlation_id,
            explanation.source.value,
            f" ({explanation.fallback_reason.value})"
            if explanation.fallback_reason
            else "",
            ", ".join(explanation.evidence.evidence_ids),
            time.perf_counter() - started,
        )
        return explanation

    def _explain(self, request: ExplainRequest) -> Explanation:
        try:
            with span("search policy sections"):
                retrieved = self._retriever.search(query_for(request))
        except Exception:
            # Whatever stops the search, the template still explains the decision.
            log.warning("could not search the policy sections", exc_info=True)
            return self._fallback(request, [], FallbackReason.RETRIEVAL_UNAVAILABLE)
        ids = [item.section.section_id for item in retrieved]
        if self._chat is None:
            return self._fallback(request, ids, FallbackReason.LLM_NOT_CONFIGURED)
        try:
            with span("ask language model", model=self._chat.name):
                raw = self._chat.complete(
                    SYSTEM_PROMPT, user_prompt(request, retrieved)
                )
        except LLMUnavailable as error:
            log.warning("no explanation from %s: %s", self._chat.name, error)
            return self._fallback(request, ids, FallbackReason.LLM_UNAVAILABLE)
        checked = citations.check(raw, ids)
        if checked.problem is not None:
            log.warning(
                "rejected the explanation from %s (%s): cited %s, retrieved %s, text %a",
                self._chat.name,
                checked.problem.value,
                list(checked.cited),
                ids,
                checked.text,
            )
            return self._fallback(request, ids, checked.problem)
        return Explanation(
            evidence=self._evidence(
                request, checked.text, checked.cited, self._chat.name
            ),
            source=ExplanationSource.LLM,
            retrieved=ids,
            corpus_sha256=self._corpus.sha256,
        )

    def _fallback(
        self, request: ExplainRequest, retrieved: list[str], reason: FallbackReason
    ) -> Explanation:
        sections = supporting_sections(request, self._key)
        text = (
            f"The action was {DECISION_WORDS[request.decision]}. {request.summary} "
            f"The policy sections behind this decision are {_listed(sections)}."
        )
        return Explanation(
            evidence=self._evidence(request, text, sections, FALLBACK_MODEL),
            source=ExplanationSource.FALLBACK,
            fallback_reason=reason,
            retrieved=retrieved,
            corpus_sha256=self._corpus.sha256,
        )

    def _evidence(
        self, request: ExplainRequest, text: str, cited: tuple[str, ...], model: str
    ) -> ExplanationEvidence:
        return ExplanationEvidence(
            correlation_id=request.correlation_id,
            plain_english_reason=text,
            evidence_ids=list(cited),
            provider_model_version=model,
            generated_at=datetime.fromtimestamp(self._clock(), UTC),
        )


def supporting_sections(request: ExplainRequest, key: AnswerKey) -> tuple[str, ...]:
    """The sections the bank's table names for the decision's reason codes, most
    important reason first. A code with no row for this decision uses its rows for
    any decision."""
    found: list[str] = []
    for code in request.reason_codes:
        rows = key.get((code, request.decision))
        if rows is None:
            rows = tuple(
                section
                for (row_code, _), sections in key.items()
                if row_code is code
                for section in sections
            )
        found.extend(rows)
    unique = tuple(dict.fromkeys(found))[:MAX_FALLBACK_SECTIONS]
    if not unique:
        raise LookupError(
            f"the table of supporting sections has no row for {request.reason_codes}"
        )
    return unique


def _listed(sections: tuple[str, ...]) -> str:
    if len(sections) == 1:
        return sections[0]
    return ", ".join(sections[:-1]) + " and " + sections[-1]
