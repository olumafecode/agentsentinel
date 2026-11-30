"""Embedding models behind one small interface (US-06a.2).

- FastEmbedEmbedder runs BAAI/bge-small-en-v1.5 locally through ONNX Runtime, with
  no PyTorch, so the service fits in a 512 MB instance. The Docker image downloads
  the model (about 67 MB) when it is built, so the service never downloads at start.
- HashEmbedder is a deterministic bag-of-words stand-in with no download. The tests
  use it, and RAG_EMBEDDING_MODEL=hash selects it.

Adapted from app/embeddings.py of the Veridane Policy Assistant
(github.com/olumafecode/AI_Engr_RAG_Prjt), where both ran on Render's free tier.
"""

import hashlib
import math
import re
from pathlib import Path
from typing import Protocol

BGE_SMALL = "BAAI/bge-small-en-v1.5"
HASH = "hash"
QUERY_PREFIX = "Represent this sentence for searching relevant passages: "
"""The instruction bge models expect in front of a search query, not a passage."""
HASH_DIMENSION = 256


class Embedder(Protocol):
    name: str
    dimension: int

    def embed_passages(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class FastEmbedEmbedder:
    def __init__(self, model_name: str, cache_dir: Path, threads: int = 1) -> None:
        import onnxruntime
        from fastembed import TextEmbedding  # imported here: it loads ONNX Runtime

        onnxruntime.set_default_logger_severity(3)  # hide hardware-discovery warnings
        cache_dir.mkdir(parents=True, exist_ok=True)
        self._model = TextEmbedding(
            model_name=model_name, cache_dir=str(cache_dir), threads=threads
        )
        self.name = model_name
        self.dimension = self._model.embedding_size
        self._query_prefix = QUERY_PREFIX if model_name.startswith("BAAI/bge") else ""

    def embed_passages(self, texts: list[str]) -> list[list[float]]:
        return [vector.tolist() for vector in self._model.embed(texts, batch_size=32)]

    def embed_query(self, text: str) -> list[float]:
        return next(iter(self._model.embed([self._query_prefix + text]))).tolist()


class HashEmbedder:
    """Signed feature hashing of lower-cased words, scaled to length 1."""

    name = HASH
    dimension = HASH_DIMENSION

    def _embed(self, text: str) -> list[float]:
        vector = [0.0] * self.dimension
        for word in re.findall(r"[a-z0-9]+", text.lower()):
            digest = hashlib.md5(word.encode("utf-8"), usedforsecurity=False).digest()
            index = int.from_bytes(digest[:4], "little") % self.dimension
            vector[index] += 1.0 if digest[4] % 2 == 0 else -1.0
        norm = math.sqrt(sum(value * value for value in vector)) or 1.0
        return [value / norm for value in vector]

    def embed_passages(self, texts: list[str]) -> list[list[float]]:
        return [self._embed(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._embed(text)


def get_embedder(model_name: str, cache_dir: Path, threads: int = 1) -> Embedder:
    if model_name == HASH:
        return HashEmbedder()
    return FastEmbedEmbedder(model_name, cache_dir, threads)
