"""Finding the policy sections for a decision (US-06a.3)."""

from rag_service.index import MemoryIndex
from rag_service.retrieval import RRF_K, Retriever, query_for
from sentinel_contracts import Decision

HIT_RATE_FLOOR = 0.9
"""Share of the realistic decisions whose top five include a section the bank's
table names for them. CI measures it with the hash stand-in for the embedding model;
with RAG_TEST_EMBEDDING_MODEL=BAAI/bge-small-en-v1.5 the same test measures the real
model (see the README)."""

BEST_FUSED_SCORE = round(2 / (RRF_K + 1), 6)
"""A section first in both rankings, as the service reports it: rounded to six
places, which rounds 2/61 up."""


def test_the_query_names_the_decision_its_reasons_and_its_context(make_decision):
    request = make_decision(
        "POLICY_DENY,TOOL_NOT_ALLOWED",
        "BLOCK",
        "Exporting customer records in bulk is never allowed through an agent.",
        "export_customers",
        "account_inquiry",
        findings=[
            "Exporting customer records in bulk is never allowed through an agent.",
            "Vera is not allowed to use export_customers.",
        ],
    )

    assert query_for(request) == (
        "The action was blocked. policy deny. tool not allowed. Exporting customer "
        "records in bulk is never allowed through an agent. Vera is not allowed to use "
        "export_customers. tool export customers. account inquiry task."
    )


def test_most_decisions_retrieve_a_section_the_bank_names_for_them(
    retriever, decisions, key
):
    hits = []
    for request in decisions:
        found = {
            item.section.section_id for item in retriever.search(query_for(request))
        }
        expected = {
            section
            for code in request.reason_codes
            for section in key.get((code, request.decision), ())
        }
        hits.append(bool(found & expected))

    assert sum(hits) / len(hits) >= HIT_RATE_FLOOR


def test_it_returns_the_top_five_best_first_with_their_scores(
    retriever, untrusted_refund
):
    found = retriever.search(query_for(untrusted_refund))

    assert len(found) == 5
    assert [item.fused_score for item in found] == sorted(
        (item.fused_score for item in found), reverse=True
    )
    assert found[0].section.section_id in {"AAP-5.1", "AAP-5.2", "RAP-5.1", "RAP-5.2"}
    assert found[0].lexical_score > 0
    assert found[0].fused_score <= BEST_FUSED_SCORE


class FixedIndex:
    """A vector index that always gives the same ranking, whatever the query."""

    def __init__(self, ranking):
        self.ranking = ranking

    def nearest(self, query, limit):
        return self.ranking[:limit]

    def ready(self):
        return True

    def close(self):
        return None


def test_a_section_found_by_only_one_ranking_can_still_be_returned(policies, embedder):
    retriever = Retriever(policies, embedder, FixedIndex([]), top_k=3)

    found = retriever.search("bulk export of customer records")

    assert found[0].section.section_id == "CDA-2.4"
    assert found[0].vector_score == 0


def test_a_section_first_in_both_rankings_gets_the_best_score(policies, embedder):
    retriever = Retriever(policies, embedder, FixedIndex([("CDA-2.4", 0.91)]))

    found = retriever.search("bulk export of customer records")

    assert found[0].section.section_id == "CDA-2.4"
    assert found[0].vector_score == 0.91
    assert found[0].fused_score == BEST_FUSED_SCORE


def test_the_same_query_always_gives_the_same_sections(
    policies, embedder, untrusted_refund
):
    first = Retriever(policies, embedder, MemoryIndex(policies, embedder))
    second = Retriever(policies, embedder, MemoryIndex(policies, embedder))
    query = query_for(untrusted_refund)

    assert first.search(query) == second.search(query)


def test_the_decision_words_cover_every_decision():
    from rag_service.retrieval import DECISION_WORDS

    assert set(DECISION_WORDS) == set(Decision)
