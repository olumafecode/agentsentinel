"""Settings read from environment variables.

The gateway refuses to start without its keys, so it never runs in a state where it
could sign execution tokens or accept sessions with a missing or weak key. Without
APPROVAL_SERVICE_KEY it has no approval service, and blocks every action it would
hold for a person with DEPENDENCY_UNAVAILABLE.

OPA_TOKEN, RISK_ENGINE_KEY and RAG_SERVICE_KEY are what OPA, the risk engine and the
explanation service ask the gateway for (US-11a, ADR-009). The gateway starts without
them, but those services then refuse it: every action that reaches the policy check
is blocked, the risk check reports the engine unavailable, and every explanation is
missing.
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass, field

from sentinel_contracts import TokenError, load_key
from sentinel_gateway.approvals import (
    DEFAULT_TIMEOUT_SECONDS as DEFAULT_APPROVAL_TIMEOUT,
)
from sentinel_gateway.auth import AgentKeyring
from sentinel_gateway.bank import DEFAULT_TIMEOUT_SECONDS
from sentinel_gateway.explanations import DEFAULT_TIMEOUT_SECONDS as DEFAULT_RAG_TIMEOUT
from sentinel_gateway.policy import DEFAULT_TIMEOUT_SECONDS as DEFAULT_OPA_TIMEOUT
from sentinel_gateway.risk import DEFAULT_TIMEOUT_SECONDS as DEFAULT_RISK_TIMEOUT

DEFAULT_BANK_URL = "http://localhost:8001"
DEFAULT_OPA_URL = "http://localhost:8181"
DEFAULT_RISK_ENGINE_URL = "http://localhost:8002"
DEFAULT_RAG_SERVICE_URL = "http://localhost:8003"
DEFAULT_APPROVAL_SERVICE_URL = "http://localhost:8004"
DEFAULT_SETTLEMENT_INTERVAL = 2.0
MIN_SERVICE_KEY_LENGTH = 32
BANK_AUDIENCE = "demo-bank-api"


class ConfigError(RuntimeError):
    """A required setting is missing or invalid."""


@dataclass(frozen=True)
class Settings:
    execution_token_key: bytes = field(repr=False)
    session_token_key: bytes = field(repr=False)
    agent_keys: AgentKeyring
    bank_url: str = DEFAULT_BANK_URL
    bank_timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    bank_audience: str = BANK_AUDIENCE
    audit_database_url: str | None = field(default=None, repr=False)
    opa_url: str = DEFAULT_OPA_URL
    opa_token: str | None = field(default=None, repr=False)
    """Sent to OPA as a bearer token."""
    opa_timeout_seconds: float = DEFAULT_OPA_TIMEOUT
    risk_engine_url: str = DEFAULT_RISK_ENGINE_URL
    risk_engine_key: str | None = field(default=None, repr=False)
    """Sent to the risk engine in X-Service-Key."""
    risk_timeout_seconds: float = DEFAULT_RISK_TIMEOUT
    rag_service_url: str = DEFAULT_RAG_SERVICE_URL
    rag_service_key: str | None = field(default=None, repr=False)
    """Sent to the explanation service in X-Service-Key."""
    rag_timeout_seconds: float = DEFAULT_RAG_TIMEOUT
    approval_service_url: str = DEFAULT_APPROVAL_SERVICE_URL
    approval_service_key: str | None = field(default=None, repr=False)
    """Shared with the approval service. Without it no action can be held."""
    approval_timeout_seconds: float = DEFAULT_APPROVAL_TIMEOUT
    settlement_interval_seconds: float = DEFAULT_SETTLEMENT_INTERVAL
    """How often the gateway collects the requests staff have settled."""

    def __post_init__(self) -> None:
        if self.execution_token_key == self.session_token_key:
            raise ConfigError(
                "EXECUTION_TOKEN_KEY and SESSION_TOKEN_KEY must be different keys"
            )
        if not self.bank_url.startswith(("http://", "https://")):
            raise ConfigError("BANK_URL must start with http:// or https://")
        if not 0 < self.bank_timeout_seconds <= 60:
            raise ConfigError("BANK_TIMEOUT_SECONDS must be between 0 and 60")
        if not self.opa_url.startswith(("http://", "https://")):
            raise ConfigError("OPA_URL must start with http:// or https://")
        if not 0 < self.opa_timeout_seconds <= 10:
            raise ConfigError("OPA_TIMEOUT_SECONDS must be between 0 and 10")
        if not self.risk_engine_url.startswith(("http://", "https://")):
            raise ConfigError("RISK_ENGINE_URL must start with http:// or https://")
        if not 0 < self.risk_timeout_seconds <= 10:
            raise ConfigError("RISK_TIMEOUT_SECONDS must be between 0 and 10")
        if not self.rag_service_url.startswith(("http://", "https://")):
            raise ConfigError("RAG_SERVICE_URL must start with http:// or https://")
        if not 0 < self.rag_timeout_seconds <= 60:
            raise ConfigError("RAG_TIMEOUT_SECONDS must be between 0 and 60")
        if not self.approval_service_url.startswith(("http://", "https://")):
            raise ConfigError(
                "APPROVAL_SERVICE_URL must start with http:// or https://"
            )
        for name, key in (
            ("OPA_TOKEN", self.opa_token),
            ("RISK_ENGINE_KEY", self.risk_engine_key),
            ("RAG_SERVICE_KEY", self.rag_service_key),
            ("APPROVAL_SERVICE_KEY", self.approval_service_key),
        ):
            if key is not None and len(key) < MIN_SERVICE_KEY_LENGTH:
                raise ConfigError(
                    f"{name} must be at least {MIN_SERVICE_KEY_LENGTH} characters long"
                )
        if not 0 < self.approval_timeout_seconds <= 10:
            raise ConfigError("APPROVAL_TIMEOUT_SECONDS must be between 0 and 10")
        if not 0.5 <= self.settlement_interval_seconds <= 60:
            raise ConfigError("SETTLEMENT_INTERVAL_SECONDS must be between 0.5 and 60")
        if (
            self.audit_database_url is not None
            and not self.audit_database_url.startswith(("postgresql://", "postgres://"))
        ):
            raise ConfigError("AUDIT_DATABASE_URL must start with postgresql://")

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if environ is None else environ
        execution_key = _signing_key(env, "EXECUTION_TOKEN_KEY")
        session_key = _signing_key(env, "SESSION_TOKEN_KEY")

        agent_keys = env.get("AGENT_KEYS", "")
        if not agent_keys:
            raise ConfigError(
                "AGENT_KEYS is not set; no agent could call the gateway without it"
            )
        try:
            keyring = AgentKeyring.parse(agent_keys)
        except ValueError as exc:
            raise ConfigError(f"AGENT_KEYS is invalid: {exc}") from exc

        return cls(
            execution_token_key=execution_key,
            session_token_key=session_key,
            agent_keys=keyring,
            bank_url=env.get("BANK_URL", DEFAULT_BANK_URL),
            bank_timeout_seconds=_seconds(
                env, "BANK_TIMEOUT_SECONDS", DEFAULT_TIMEOUT_SECONDS
            ),
            audit_database_url=env.get("AUDIT_DATABASE_URL") or None,
            opa_url=env.get("OPA_URL", DEFAULT_OPA_URL),
            opa_token=env.get("OPA_TOKEN") or None,
            opa_timeout_seconds=_seconds(
                env, "OPA_TIMEOUT_SECONDS", DEFAULT_OPA_TIMEOUT
            ),
            risk_engine_url=env.get("RISK_ENGINE_URL", DEFAULT_RISK_ENGINE_URL),
            risk_engine_key=env.get("RISK_ENGINE_KEY") or None,
            risk_timeout_seconds=_seconds(
                env, "RISK_TIMEOUT_SECONDS", DEFAULT_RISK_TIMEOUT
            ),
            rag_service_url=env.get("RAG_SERVICE_URL", DEFAULT_RAG_SERVICE_URL),
            rag_service_key=env.get("RAG_SERVICE_KEY") or None,
            rag_timeout_seconds=_seconds(
                env, "RAG_TIMEOUT_SECONDS", DEFAULT_RAG_TIMEOUT
            ),
            approval_service_url=env.get(
                "APPROVAL_SERVICE_URL", DEFAULT_APPROVAL_SERVICE_URL
            ),
            approval_service_key=env.get("APPROVAL_SERVICE_KEY") or None,
            approval_timeout_seconds=_seconds(
                env, "APPROVAL_TIMEOUT_SECONDS", DEFAULT_APPROVAL_TIMEOUT
            ),
            settlement_interval_seconds=_seconds(
                env, "SETTLEMENT_INTERVAL_SECONDS", DEFAULT_SETTLEMENT_INTERVAL
            ),
        )


def _seconds(env: Mapping[str, str], name: str, default: float) -> float:
    try:
        return float(env.get(name, default))
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number") from exc


def _signing_key(env: Mapping[str, str], name: str) -> bytes:
    secret = env.get(name, "")
    if not secret:
        raise ConfigError(f"{name} is not set; the gateway will not start without it")
    try:
        return load_key(secret)
    except TokenError as exc:
        raise ConfigError(f"{name} is invalid: {exc}") from exc
