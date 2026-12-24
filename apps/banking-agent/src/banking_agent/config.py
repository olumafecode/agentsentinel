"""Vera's settings (US-17).

Vera knows where the gateway is and holds her own agent key for it. That is all. She
has no bank address, no execution token key and no session key, so she cannot reach a
bank tool except through the gateway (ADR-001), and she cannot make up a customer
session (ADR-012). Settings from the environment that belong to other services are
ignored even when they are present.

``VERA_MODE`` is the one setting that decides who plans her calls (US-24.4): a script,
which is the default, or a language model. Only live mode reads the model's key.
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from urllib.parse import urlsplit

from banking_agent.llm import ModelSettings

DEFAULT_GATEWAY_URL = "http://localhost:8000"
DEFAULT_AGENT_ID = "AGT-001"
DEFAULT_TIMEOUT_SECONDS = 15.0


class ConfigError(RuntimeError):
    """A required setting is missing or invalid."""


class Mode(StrEnum):
    SCRIPTED = "scripted"
    LIVE = "live"

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "Mode":
        """Who plans Vera's calls. Unset or empty means the script."""
        env = os.environ if environ is None else environ
        chosen = env.get("VERA_MODE", "").strip().lower()
        try:
            return cls(chosen) if chosen else cls.SCRIPTED
        except ValueError:
            raise ConfigError("VERA_MODE must be scripted or live") from None


@dataclass(frozen=True)
class VeraSettings:
    gateway_url: str
    agent_key: str = field(repr=False)
    agent_id: str = DEFAULT_AGENT_ID
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS

    def __post_init__(self) -> None:
        if not self.gateway_url.startswith(("http://", "https://")):
            raise ConfigError("GATEWAY_URL must start with http:// or https://")
        if not self.agent_key:
            raise ConfigError("VERA_AGENT_KEY is not set; Vera cannot call the gateway")

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "VeraSettings":
        env = os.environ if environ is None else environ
        return cls(
            gateway_url=env.get("GATEWAY_URL", DEFAULT_GATEWAY_URL),
            agent_key=env.get("VERA_AGENT_KEY", ""),
            agent_id=env.get("VERA_AGENT_ID", DEFAULT_AGENT_ID),
        )


@dataclass(frozen=True)
class LiveSettings:
    """What live mode needs on top of Vera's own settings."""

    api_key: str = field(repr=False)
    runs_folder: Path
    """Where the record of each live run is written (US-24.2)."""
    model: ModelSettings = field(default_factory=ModelSettings)

    def __post_init__(self) -> None:
        if not self.api_key:
            raise ConfigError("GROQ_API_KEY is not set, and live mode needs it")
        address = urlsplit(self.model.base_url)
        local = address.hostname in {"localhost", "127.0.0.1"}
        if address.scheme != "https" and not (address.scheme == "http" and local):
            raise ConfigError("VERA_LLM_BASE_URL must start with https://")

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "LiveSettings":
        env = os.environ if environ is None else environ
        folder = env.get("VERA_RUNS_FOLDER", "")
        if not folder:
            raise ConfigError(
                "VERA_RUNS_FOLDER is not set; every live run is recorded there"
            )
        pinned = ModelSettings()
        return cls(
            api_key=env.get("GROQ_API_KEY", "").strip(),
            runs_folder=Path(folder),
            model=ModelSettings(
                base_url=env.get("VERA_LLM_BASE_URL") or pinned.base_url,
                model=env.get("VERA_LLM_MODEL") or pinned.model,
            ),
        )
