"""Where the policy sections' embeddings are searched (US-06a.2, ADR-005, ADR-019).

- PgVectorIndex searches rag.policy_sections in PostgreSQL by cosine distance, with
  pgvector. ``ingest`` writes the sections there; the index answers only while the
  stored sections are the packaged corpus embedded with the configured model, so a
  service never cites text other than what it ships with.
- MemoryIndex does the same search in memory. It is used without a database: in the
  tests, and when RAG_DATABASE_URL is not set.

Only citable sections are stored; a withdrawn one is never retrieved.
"""

from collections.abc import Sequence
from typing import Protocol, Self

import numpy as np
import psycopg
from psycopg_pool import ConnectionPool

from rag_service.corpus import Corpus
from rag_service.embeddings import Embedder

_INGEST_LOCK = 7_021_786_416_712_066_003


class IndexNotReady(RuntimeError):
    """The stored sections are missing, or are not the corpus the service ships with."""


class VectorIndex(Protocol):
    def nearest(self, query: Sequence[float], limit: int) -> list[tuple[str, float]]:
        """The ``limit`` closest sections as (section ID, cosine similarity), best first."""
        ...

    def ready(self) -> bool: ...

    def close(self) -> None: ...


class MemoryIndex:
    def __init__(self, corpus: Corpus, embedder: Embedder) -> None:
        sections = corpus.citable
        self._ids = [section.section_id for section in sections]
        vectors = np.array(
            embedder.embed_passages([section.passage() for section in sections]),
            dtype=float,
        )
        self._vectors = vectors / np.linalg.norm(vectors, axis=1, keepdims=True)

    def nearest(self, query: Sequence[float], limit: int) -> list[tuple[str, float]]:
        vector = np.asarray(query, dtype=float)
        similarities = self._vectors @ (vector / (np.linalg.norm(vector) or 1.0))
        ranked = sorted(
            zip(self._ids, similarities.tolist(), strict=True),
            key=lambda item: (-item[1], item[0]),
        )
        return ranked[:limit]

    def ready(self) -> bool:
        return True

    def close(self) -> None:
        return None


class PgVectorIndex:
    def __init__(
        self, pool: ConnectionPool, corpus: Corpus, embedder: Embedder
    ) -> None:
        self._pool = pool
        self._corpus_sha256 = corpus.sha256
        self._model = embedder.name

    @classmethod
    def connect(
        cls,
        url: str,
        corpus: Corpus,
        embedder: Embedder,
        *,
        timeout_seconds: float = 5.0,
        wait: bool = False,
    ) -> Self:
        """Open a connection pool. By default the connections are made in the
        background, so the service can start while the database is starting; it
        reports not ready until then."""
        pool = ConnectionPool(
            url,
            min_size=1,
            max_size=4,
            timeout=timeout_seconds,
            open=False,
            name="rag-service",
        )
        pool.open(wait=wait, timeout=timeout_seconds)
        return cls(pool, corpus, embedder)

    def nearest(self, query: Sequence[float], limit: int) -> list[tuple[str, float]]:
        literal = vector_literal(query)
        with self._pool.connection() as conn:
            rows = conn.execute(
                "SELECT section_id, 1 - (embedding <=> %s::vector)"
                " FROM rag.policy_sections WHERE corpus_sha256 = %s"
                " ORDER BY embedding <=> %s::vector, section_id LIMIT %s",
                (literal, self._corpus_sha256, literal, limit),
            ).fetchall()
        if not rows:
            raise IndexNotReady("no stored policy sections match the packaged corpus")
        return [(section_id, float(similarity)) for section_id, similarity in rows]

    def ready(self) -> bool:
        """True when the stored sections are the packaged corpus, embedded with the
        configured model."""
        try:
            with self._pool.connection(timeout=2.0) as conn:
                row = conn.execute(
                    "SELECT 1 FROM rag.corpus"
                    " WHERE corpus_sha256 = %s AND embedding_model = %s",
                    (self._corpus_sha256, self._model),
                ).fetchone()
        except psycopg.Error:
            return False
        return row is not None

    def close(self) -> None:
        self._pool.close()


def ingest(url: str, corpus: Corpus, embedder: Embedder) -> bool:
    """Store the corpus's citable sections with their embeddings, replacing whatever
    was stored. Returns False, and changes nothing, when they are already stored."""
    sections = corpus.citable
    with psycopg.connect(url) as conn, conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (_INGEST_LOCK,))
        stored = conn.execute(
            "SELECT corpus_sha256, embedding_model FROM rag.corpus"
        ).fetchall()
        if stored == [(corpus.sha256, embedder.name)]:
            return False
        vectors = embedder.embed_passages([section.passage() for section in sections])
        conn.execute("DELETE FROM rag.corpus")
        conn.execute(
            "INSERT INTO rag.corpus (corpus_sha256, embedding_model, dimension)"
            " VALUES (%s, %s, %s)",
            (corpus.sha256, embedder.name, embedder.dimension),
        )
        with conn.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO rag.policy_sections (corpus_sha256, section_id, document_id,"
                " document_title, version, part, title, body, embedding)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::vector)",
                [
                    (
                        corpus.sha256,
                        section.section_id,
                        section.document_id,
                        section.document_title,
                        section.version,
                        section.part,
                        section.title,
                        section.text,
                        vector_literal(vector),
                    )
                    for section, vector in zip(sections, vectors, strict=True)
                ],
            )
    return True


def vector_literal(vector: Sequence[float]) -> str:
    """A vector as pgvector's text form, such as [0.1,-0.25]."""
    return "[" + ",".join(f"{float(value):.8g}" for value in vector) + "]"
