"""Settings read from environment variables.

Every setting has a default that works on a developer's machine, except two keys.
Without GROQ_API_KEY the service still answers, with the fixed fallback explanation,
and reports the language model as not configured. RAG_SERVICE_KEY, which the gateway
sends with every call, is needed by the HTTP service and checked when it is built
(US-11a, ADR-009); the setup command does not need it.
"""

import math
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from rag_service.embeddings import BGE_SMALL, HASH
from rag_service.llm import GROQ_BASE_URL, GROQ_MODEL
from rag_service.retrieval import TOP_K

PROVIDERS = ("groq", "mock")
REASONING_EFFORTS = ("", "low", "medium", "high")
DEFAULT_CACHE_DIR = Path.home() / ".cache" / "agentsentinel" / "fastembed"
MIN_KEY_LENGTH = 32


class ConfigError(RuntimeError):
    """A setting is missing or invalid."""


def default_policy_dir() -> Path:
    """data/policy-documents of the repository this package was installed from. The
    Docker image sets RAG_POLICY_DIR instead."""
    return Path(__file__).resolve().parents[4] / "data" / "policy-documents"


@dataclass(frozen=True)
class Settings:
    policy_dir: Path = field(default_factory=default_policy_dir)
    database_url: str | None = field(default=None, repr=False)
    """PostgreSQL with the rag schema. Without it, sections are searched in memory."""
    embedding_model: str = BGE_SMALL
    model_cache_dir: Path = DEFAULT_CACHE_DIR
    embedding_threads: int = 1
    llm_provider: str = "groq"
    groq_api_key: str | None = field(default=None, repr=False)
    llm_base_url: str = GROQ_BASE_URL
    llm_model: str = GROQ_MODEL
    llm_timeout_seconds: float = 8.0
    llm_max_tokens: int = 1024
    llm_reasoning_effort: str = "low"
    top_k: int = TOP_K
    service_key: str = field(default="", repr=False)
    """Shared with the gateway, which sends it in X-Service-Key."""

    def __post_init__(self) -> None:
        if not self.policy_dir.is_dir():
            raise ConfigError(
                f"RAG_POLICY_DIR {self.policy_dir} is not a folder of policy documents"
            )
        if self.database_url is not None and not self.database_url.startswith(
            ("postgresql://", "postgres://")
        ):
            raise ConfigError("RAG_DATABASE_URL must start with postgresql://")
        if not self.embedding_model:
            raise ConfigError(f"RAG_EMBEDDING_MODEL must name a model, or {HASH}")
        if not 1 <= self.embedding_threads <= 16:
            raise ConfigError("RAG_EMBEDDING_THREADS must be between 1 and 16")
        if self.llm_provider not in PROVIDERS:
            raise ConfigError(f"RAG_LLM_PROVIDER must be one of {', '.join(PROVIDERS)}")
        if not self.llm_base_url.startswith(("http://", "https://")):
            raise ConfigError("RAG_LLM_BASE_URL must start with http:// or https://")
        if not 0 < self.llm_timeout_seconds <= 30:
            raise ConfigError("RAG_LLM_TIMEOUT_SECONDS must be between 0 and 30")
        if not 64 <= self.llm_max_tokens <= 8192:
            raise ConfigError("RAG_LLM_MAX_TOKENS must be between 64 and 8192")
        if self.llm_reasoning_effort not in REASONING_EFFORTS:
            raise ConfigError(
                "RAG_LLM_REASONING_EFFORT must be low, medium, high or empty"
            )
        if not 1 <= self.top_k <= 20:
            raise ConfigError("RAG_TOP_K must be between 1 and 20")

    def require_service_key(self) -> str:
        if len(self.service_key) < MIN_KEY_LENGTH:
            raise ConfigError(
                f"RAG_SERVICE_KEY must be at least {MIN_KEY_LENGTH} characters long"
            )
        return self.service_key

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if environ is None else environ
        given = {
            "policy_dir": _path(env, "RAG_POLICY_DIR"),
            "database_url": env.get("RAG_DATABASE_URL") or None,
            "embedding_model": env.get("RAG_EMBEDDING_MODEL"),
            "model_cache_dir": _path(env, "RAG_MODEL_CACHE_DIR"),
            "embedding_threads": _number(env, "RAG_EMBEDDING_THREADS", int),
            "llm_provider": env.get("RAG_LLM_PROVIDER"),
            "groq_api_key": env.get("GROQ_API_KEY") or None,
            "llm_base_url": env.get("RAG_LLM_BASE_URL"),
            "llm_model": env.get("RAG_LLM_MODEL"),
            "llm_timeout_seconds": _number(env, "RAG_LLM_TIMEOUT_SECONDS", float),
            "llm_max_tokens": _number(env, "RAG_LLM_MAX_TOKENS", int),
            "llm_reasoning_effort": env.get("RAG_LLM_REASONING_EFFORT"),
            "top_k": _number(env, "RAG_TOP_K", int),
            "service_key": env.get("RAG_SERVICE_KEY"),
        }
        return cls(
            **{name: value for name, value in given.items() if value is not None}
        )


def _path(env: Mapping[str, str], name: str) -> Path | None:
    value = env.get(name)
    return Path(value) if value else None


def _number[T: (int, float)](
    env: Mapping[str, str], name: str, kind: type[T]
) -> T | None:
    value = env.get(name)
    if value is None or value == "":
        return None
    try:
        number = kind(value)
    except ValueError as exc:
        raise ConfigError(
            f"{name} must be a whole number"
            if kind is int
            else f"{name} must be a number"
        ) from exc
    if isinstance(number, float) and not math.isfinite(number):
        raise ConfigError(f"{name} must be a finite number")
    return number
