"""Settings from the environment."""

from pathlib import Path

import pytest

from rag_service.config import (
    DEFAULT_CACHE_DIR,
    ConfigError,
    Settings,
    default_policy_dir,
)
from rag_service.embeddings import BGE_SMALL
from rag_service.llm import GROQ_BASE_URL, GROQ_MODEL


def test_without_settings_it_runs_from_the_repository_with_the_real_model():
    settings = Settings.from_env({})

    assert settings.policy_dir == default_policy_dir()
    assert settings.policy_dir.joinpath("README.md").is_file()
    assert settings.database_url is None
    assert settings.embedding_model == BGE_SMALL
    assert settings.model_cache_dir == DEFAULT_CACHE_DIR
    assert settings.llm_provider == "groq"
    assert settings.groq_api_key is None
    assert (settings.llm_base_url, settings.llm_model) == (GROQ_BASE_URL, GROQ_MODEL)
    assert settings.llm_timeout_seconds == 8.0
    assert settings.top_k == 5


def test_every_setting_is_read(tmp_path):
    settings = Settings.from_env(
        {
            "RAG_POLICY_DIR": str(default_policy_dir()),
            "RAG_DATABASE_URL": "postgresql://rag_service:secret@db:5432/agentsentinel",
            "RAG_EMBEDDING_MODEL": "hash",
            "RAG_MODEL_CACHE_DIR": str(tmp_path),
            "RAG_EMBEDDING_THREADS": "2",
            "RAG_LLM_PROVIDER": "mock",
            "GROQ_API_KEY": "gsk_test",
            "RAG_LLM_BASE_URL": "https://llm.example.test/v1",
            "RAG_LLM_MODEL": "other-model",
            "RAG_LLM_TIMEOUT_SECONDS": "2.5",
            "RAG_LLM_MAX_TOKENS": "512",
            "RAG_LLM_REASONING_EFFORT": "",
            "RAG_TOP_K": "8",
            "RAG_SERVICE_KEY": "rag-service-key-for-tests-0123456789",
        }
    )

    assert settings.database_url.startswith("postgresql://rag_service")
    assert settings.model_cache_dir == Path(tmp_path)
    assert (settings.embedding_model, settings.embedding_threads) == ("hash", 2)
    assert (settings.llm_provider, settings.groq_api_key) == ("mock", "gsk_test")
    assert settings.llm_timeout_seconds == 2.5
    assert (settings.llm_max_tokens, settings.llm_reasoning_effort) == (512, "")
    assert settings.top_k == 8
    assert settings.service_key == "rag-service-key-for-tests-0123456789"


def test_secrets_stay_out_of_the_settings_text():
    settings = Settings.from_env(
        {
            "GROQ_API_KEY": "gsk_secret",
            "RAG_DATABASE_URL": "postgresql://u:pw@db/x",
            "RAG_SERVICE_KEY": "rag-service-key-for-tests-0123456789",
        }
    )

    assert "gsk_secret" not in repr(settings)
    assert "pw@db" not in repr(settings)
    assert "rag-service-key" not in repr(settings)


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"RAG_POLICY_DIR": "/no/such/folder"}, "is not a folder"),
        ({"RAG_DATABASE_URL": "mysql://db"}, "must start with postgresql://"),
        ({"RAG_EMBEDDING_THREADS": "0"}, "between 1 and 16"),
        ({"RAG_EMBEDDING_THREADS": "two"}, "must be a whole number"),
        ({"RAG_LLM_PROVIDER": "openai"}, "must be one of groq, mock"),
        ({"RAG_LLM_BASE_URL": "llm.example.test"}, "must start with http"),
        ({"RAG_LLM_TIMEOUT_SECONDS": "0"}, "between 0 and 30"),
        ({"RAG_LLM_TIMEOUT_SECONDS": "inf"}, "must be a finite number"),
        ({"RAG_LLM_TIMEOUT_SECONDS": "soon"}, "must be a number"),
        ({"RAG_LLM_MAX_TOKENS": "10"}, "between 64 and 8192"),
        ({"RAG_LLM_REASONING_EFFORT": "maximum"}, "low, medium, high or empty"),
        ({"RAG_TOP_K": "50"}, "between 1 and 20"),
    ],
)
def test_an_invalid_setting_stops_the_service(env, message):
    with pytest.raises(ConfigError, match=message):
        Settings.from_env(env)


def test_an_empty_model_name_is_refused():
    with pytest.raises(ConfigError, match="must name a model"):
        Settings(embedding_model="")
