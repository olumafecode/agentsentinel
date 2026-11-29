"""Settings read from environment variables."""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from risk_engine.model import MODEL_DIR


class ConfigError(RuntimeError):
    """A setting is missing or invalid."""


@dataclass(frozen=True)
class Settings:
    model_dir: Path = MODEL_DIR
    """Folder with model-card.json and the artifact it names."""

    def __post_init__(self) -> None:
        if not self.model_dir.is_dir():
            raise ConfigError(f"RISK_MODEL_DIR {self.model_dir} is not a folder")

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if environ is None else environ
        folder = env.get("RISK_MODEL_DIR")
        return cls(model_dir=Path(folder)) if folder else cls()
