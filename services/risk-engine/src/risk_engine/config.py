"""Settings read from environment variables.

RISK_ENGINE_KEY has no default: the gateway sends it with every call, and the service
refuses to start without it (US-11a, ADR-009).
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from risk_engine.model import MODEL_DIR

MIN_KEY_LENGTH = 32


class ConfigError(RuntimeError):
    """A setting is missing or invalid."""


@dataclass(frozen=True)
class Settings:
    model_dir: Path = MODEL_DIR
    """Folder with model-card.json and the artifact it names."""
    service_key: str = field(default="", repr=False)
    """Shared with the gateway, which sends it in X-Service-Key. The HTTP service
    needs it; it is checked when the service is built."""

    def __post_init__(self) -> None:
        if not self.model_dir.is_dir():
            raise ConfigError(f"RISK_MODEL_DIR {self.model_dir} is not a folder")

    def require_service_key(self) -> str:
        if len(self.service_key) < MIN_KEY_LENGTH:
            raise ConfigError(
                f"RISK_ENGINE_KEY must be at least {MIN_KEY_LENGTH} characters long"
            )
        return self.service_key

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if environ is None else environ
        folder = env.get("RISK_MODEL_DIR")
        key = env.get("RISK_ENGINE_KEY", "")
        if folder:
            return cls(model_dir=Path(folder), service_key=key)
        return cls(service_key=key)
