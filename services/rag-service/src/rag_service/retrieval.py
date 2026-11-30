"""Finding the policy sections that bear on a decision (US-06a.3).

The query is built from the decision itself: what was decided, its reason codes in
words, the sentence of every check that objected, the tool and the task. The
sections are ranked twice, by vector similarity and by BM25 keyword score, and the
two rankings are fused with reciprocal rank fusion (RRF): a section scores
1 / (60 + rank) in each ranking it is in, and the sums are sorted. RRF needs no
calibration between cosine similarities and BM25 scores, which live on different
scales. The answer key in data/policy-documents/README.md is never consulted, so
that the citation sample of NFR-07 measures what this finds (ADR-019).

The fusion is adapted from app/retrieval.py of the Veridane Policy Assistant
(github.com/olumafecode/AI_Engr_RAG_Prjt).
"""

from dataclasses import dataclass

from rag_service.corpus import Corpus, Section
from rag_service.embeddings import Embedder
from rag_service.index import VectorIndex
from rag_service.lexical import BM25
from sentinel_contracts import Decision, ExplainRequest

RRF_K = 60
TOP_K = 5
CANDIDATE_POOL = 30

DECISION_WORDS = {
    Decision.ALLOW: "allowed after a person approved it",
    Decision.HUMAN_REVIEW: "held for a person's approval",
    Decision.BLOCK: "blocked",
    Decision.QUARANTINE: "blocked and the agent quarantined",
}


@dataclass(frozen=True)
class Retrieved:
    section: Section
    vector_score: float
    """Cosine similarity with the query; 0 when the section was outside the pool."""
    lexical_score: float
    """BM25 score; 0 when the section shares no keyword with the query."""
    fused_score: float


class Retriever:
    def __init__(
        self,
        corpus: Corpus,
        embedder: Embedder,
        index: VectorIndex,
        *,
        top_k: int = TOP_K,
        candidate_pool: int = CANDIDATE_POOL,
    ) -> None:
        self._sections = corpus.citable
        self._by_id = {section.section_id: section for section in self._sections}
        self._bm25 = BM25([section.passage() for section in self._sections])
        self._embedder = embedder
        self._index = index
        self._top_k = top_k
        self._pool = candidate_pool

    def search(self, query: str) -> list[Retrieved]:
        """The best ``top_k`` sections for the query, best first."""
        by_vector = self._index.nearest(self._embedder.embed_query(query), self._pool)
        by_keyword = [
            (self._sections[index].section_id, score)
            for index, score in self._bm25.top(query, self._pool)
        ]
        fused: dict[str, float] = {}
        for ranking in (by_vector, by_keyword):
            for rank, (section_id, _) in enumerate(ranking, start=1):
                fused[section_id] = fused.get(section_id, 0.0) + 1 / (RRF_K + rank)
        vector_scores, keyword_scores = dict(by_vector), dict(by_keyword)
        ranked = sorted(fused.items(), key=lambda item: (-item[1], item[0]))[
            : self._top_k
        ]
        return [
            Retrieved(
                section=self._by_id[section_id],
                vector_score=round(vector_scores.get(section_id, 0.0), 4),
                lexical_score=round(keyword_scores.get(section_id, 0.0), 4),
                fused_score=round(score, 6),
            )
            for section_id, score in ranked
        ]


def query_for(request: ExplainRequest) -> str:
    """What to search for: the decision in words, its reasons, the sentence of every
    check that objected, and the tool and task it was about."""
    parts = [
        f"The action was {DECISION_WORDS[request.decision]}",
        *(code.value.replace("_", " ").lower() for code in request.reason_codes),
        request.summary,
        *(finding for finding in request.findings if finding != request.summary),
        f"tool {request.tool_name.replace('_', ' ')}",
        f"{request.task_type.value.replace('_', ' ')} task",
    ]
    return ". ".join(part.rstrip(".") for part in parts) + "."
