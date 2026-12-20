"""Settings and agent keys: the gateway will not start in an unsafe state."""

import pytest

from sentinel_gateway.auth import AgentKeyring, bearer_credentials
from sentinel_gateway.config import (
    DEFAULT_APPROVAL_SERVICE_URL,
    DEFAULT_BANK_URL,
    DEFAULT_OPA_URL,
    DEFAULT_RAG_SERVICE_URL,
    DEFAULT_RISK_ENGINE_URL,
    ConfigError,
    Settings,
)

EXECUTION = "execution-key-from-the-environment-0123456789"
SESSION = "session-key-from-the-environment-0123456789ab"
VERA = "vera-key-from-the-environment-0123456789abcd"
ATLAS = "atlas-key-from-the-environment-0123456789abc"
APPROVALS = "approval-key-from-the-environment-0123456789"
OPA_TOKEN = "opa-token-from-the-environment-0123456789ab"
RISK_KEY = "risk-engine-key-from-the-environment-012345"
RAG_KEY = "rag-service-key-from-the-environment-012345"

ENV = {
    "EXECUTION_TOKEN_KEY": EXECUTION,
    "SESSION_TOKEN_KEY": SESSION,
    "AGENT_KEYS": f"AGT-001:{VERA}",
}


def test_settings_are_read_from_the_environment():
    settings = Settings.from_env(
        {
            **ENV,
            "AGENT_KEYS": f" AGT-001:{VERA} , AGT-002:{ATLAS},",
            "BANK_URL": "https://bank.internal:8443",
            "BANK_TIMEOUT_SECONDS": "2.5",
            "AUDIT_DATABASE_URL": "postgresql://sentinel_gateway:pw@postgres:5432/db",
            "OPA_URL": "http://opa:8181",
            "OPA_TOKEN": OPA_TOKEN,
            "OPA_TIMEOUT_SECONDS": "0.5",
            "RISK_ENGINE_URL": "http://risk-engine:8002",
            "RISK_ENGINE_KEY": RISK_KEY,
            "RISK_TIMEOUT_SECONDS": "0.25",
            "RAG_SERVICE_URL": "http://rag-service:8003",
            "RAG_SERVICE_KEY": RAG_KEY,
            "RAG_TIMEOUT_SECONDS": "12",
            "APPROVAL_SERVICE_URL": "http://approval-service:8004",
            "APPROVAL_SERVICE_KEY": APPROVALS,
            "APPROVAL_TIMEOUT_SECONDS": "1.5",
            "SETTLEMENT_INTERVAL_SECONDS": "5",
        }
    )

    assert settings.execution_token_key == EXECUTION.encode()
    assert settings.session_token_key == SESSION.encode()
    assert settings.agent_keys.agent_ids == {"AGT-001", "AGT-002"}
    assert settings.bank_url == "https://bank.internal:8443"
    assert settings.bank_timeout_seconds == 2.5
    assert settings.audit_database_url.endswith("@postgres:5432/db")
    assert settings.opa_url == "http://opa:8181"
    assert settings.opa_token == OPA_TOKEN
    assert settings.opa_timeout_seconds == 0.5
    assert settings.risk_engine_url == "http://risk-engine:8002"
    assert settings.risk_engine_key == RISK_KEY
    assert settings.risk_timeout_seconds == 0.25
    assert settings.rag_service_url == "http://rag-service:8003"
    assert settings.rag_service_key == RAG_KEY
    assert settings.rag_timeout_seconds == 12.0
    assert settings.approval_service_url == "http://approval-service:8004"
    assert settings.approval_service_key == APPROVALS
    assert settings.approval_timeout_seconds == 1.5
    assert settings.settlement_interval_seconds == 5.0


def test_without_a_database_the_audit_trail_goes_to_standard_output():
    assert Settings.from_env(ENV).audit_database_url is None


def test_every_service_the_gateway_calls_has_a_local_default():
    settings = Settings.from_env(ENV)

    assert settings.bank_url == DEFAULT_BANK_URL
    assert settings.opa_url == DEFAULT_OPA_URL
    assert settings.opa_timeout_seconds == 2.0
    assert settings.risk_engine_url == DEFAULT_RISK_ENGINE_URL
    assert settings.risk_timeout_seconds == 1.0
    assert settings.rag_service_url == DEFAULT_RAG_SERVICE_URL
    assert settings.rag_timeout_seconds == 20.0
    assert settings.approval_service_url == DEFAULT_APPROVAL_SERVICE_URL
    assert settings.approval_service_key is None
    assert settings.opa_token is None
    assert settings.risk_engine_key is None
    assert settings.rag_service_key is None
    assert settings.approval_timeout_seconds == 3.0
    assert settings.settlement_interval_seconds == 2.0


def test_keys_never_appear_in_the_settings_repr():
    text = repr(
        Settings.from_env(
            {
                **ENV,
                "AUDIT_DATABASE_URL": "postgresql://u:dbsecret@h/d",
                "APPROVAL_SERVICE_KEY": APPROVALS,
                "OPA_TOKEN": OPA_TOKEN,
                "RISK_ENGINE_KEY": RISK_KEY,
                "RAG_SERVICE_KEY": RAG_KEY,
            }
        )
    )

    assert EXECUTION not in text
    assert SESSION not in text
    assert VERA not in text
    assert "dbsecret" not in text
    assert APPROVALS not in text
    assert OPA_TOKEN not in text
    assert RISK_KEY not in text
    assert RAG_KEY not in text
    assert "AGT-001" in text


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"EXECUTION_TOKEN_KEY": ""}, "EXECUTION_TOKEN_KEY is not set"),
        ({"SESSION_TOKEN_KEY": "short"}, "SESSION_TOKEN_KEY is invalid"),
        ({"SESSION_TOKEN_KEY": EXECUTION}, "must be different keys"),
        ({"AGENT_KEYS": ""}, "AGENT_KEYS is not set"),
        ({"AGENT_KEYS": "AGT-001"}, "AGENT_KEYS is invalid"),
        ({"AGENT_KEYS": "AGT-001:short"}, "at least 32 characters"),
        ({"AGENT_KEYS": f"vera:{VERA}"}, "not an agent ID"),
        ({"AGENT_KEYS": f"AGT-001:{VERA},AGT-001:{ATLAS}"}, "more than one key"),
        ({"AGENT_KEYS": f"AGT-001:{VERA},AGT-002:{VERA}"}, "its own key"),
        ({"BANK_URL": "bank:8001"}, "BANK_URL must start with"),
        ({"BANK_TIMEOUT_SECONDS": "soon"}, "must be a number"),
        ({"BANK_TIMEOUT_SECONDS": "0"}, "between 0 and 60"),
        ({"BANK_TIMEOUT_SECONDS": "nan"}, "between 0 and 60"),
        ({"OPA_URL": "opa:8181"}, "OPA_URL must start"),
        ({"OPA_TIMEOUT_SECONDS": "fast"}, "OPA_TIMEOUT_SECONDS must be a number"),
        ({"OPA_TIMEOUT_SECONDS": "0"}, "between 0 and 10"),
        ({"OPA_TIMEOUT_SECONDS": "11"}, "between 0 and 10"),
        ({"OPA_TIMEOUT_SECONDS": "inf"}, "between 0 and 10"),
        ({"RISK_ENGINE_URL": "risk-engine:8002"}, "RISK_ENGINE_URL must start"),
        ({"RISK_TIMEOUT_SECONDS": "slow"}, "RISK_TIMEOUT_SECONDS must be a number"),
        ({"RISK_TIMEOUT_SECONDS": "0"}, "between 0 and 10"),
        ({"RISK_TIMEOUT_SECONDS": "10.5"}, "between 0 and 10"),
        ({"RAG_SERVICE_URL": "rag-service:8003"}, "RAG_SERVICE_URL must start"),
        ({"RAG_TIMEOUT_SECONDS": "later"}, "RAG_TIMEOUT_SECONDS must be a number"),
        ({"RAG_TIMEOUT_SECONDS": "0"}, "between 0 and 60"),
        ({"RAG_TIMEOUT_SECONDS": "61"}, "between 0 and 60"),
        ({"AUDIT_DATABASE_URL": "mysql://db"}, "must start with postgresql://"),
        ({"APPROVAL_SERVICE_URL": "approvals:8004"}, "APPROVAL_SERVICE_URL must start"),
        ({"APPROVAL_SERVICE_KEY": "short"}, "at least 32 characters"),
        ({"OPA_TOKEN": "short"}, "OPA_TOKEN must be at least 32 characters"),
        ({"RISK_ENGINE_KEY": "short"}, "RISK_ENGINE_KEY must be at least 32"),
        ({"RAG_SERVICE_KEY": "short"}, "RAG_SERVICE_KEY must be at least 32"),
        ({"APPROVAL_TIMEOUT_SECONDS": "0"}, "between 0 and 10"),
        ({"APPROVAL_TIMEOUT_SECONDS": "never"}, "must be a number"),
        ({"SETTLEMENT_INTERVAL_SECONDS": "0.1"}, "between 0.5 and 60"),
        ({"SETTLEMENT_INTERVAL_SECONDS": "nan"}, "between 0.5 and 60"),
    ],
)
def test_missing_or_unsafe_settings_stop_the_gateway(change, message):
    with pytest.raises(ConfigError, match=message):
        Settings.from_env({**ENV, **change})


def test_an_agent_is_identified_by_its_key():
    keyring = AgentKeyring({"AGT-001": VERA, "AGT-002": ATLAS})

    assert keyring.authenticate(VERA) == "AGT-001"
    assert keyring.authenticate(ATLAS) == "AGT-002"
    assert keyring.authenticate(VERA + "x") is None
    assert keyring.authenticate("") is None


def test_the_keyring_needs_at_least_one_agent():
    with pytest.raises(ValueError, match="at least one"):
        AgentKeyring({})


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        (None, None),
        ("", None),
        ("Bearer abc", "abc"),
        ("bearer  abc ", "abc"),
        ("Basic abc", None),
        ("Bearer", None),
    ],
)
def test_the_key_is_read_from_a_bearer_header(header, expected):
    assert bearer_credentials(header) == expected
