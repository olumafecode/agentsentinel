"""Settings read from environment variables.

DASHBOARD_SESSION_KEY has no default: it signs the forms, so a page from another
site cannot submit one in a signed-in member of staff's name. Without
AUDIT_READER_DATABASE_URL the dashboard still works, but shows no audit trail and no
explanations. GATEWAY_URL, OPA_URL, RISK_ENGINE_URL, RAG_SERVICE_URL and BANK_URL
are optional: the overview's service health panel checks each one that is set.
BUILD_SHA is the commit the image was built from, which every page's footer shows; the
dashboard image sets it, from the Images workflow on main (US-11a.5).
"""

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

MIN_KEY_LENGTH = 32
DEFAULT_APPROVAL_SERVICE_URL = "http://localhost:8004"
DEFAULT_TIMEOUT_SECONDS = 5.0
HEALTH_SETTINGS = (
    "GATEWAY_URL",
    "OPA_URL",
    "RISK_ENGINE_URL",
    "RAG_SERVICE_URL",
    "BANK_URL",
)
"""The services the health panel checks besides the approval service, whose
address is APPROVAL_SERVICE_URL."""
COMMIT = re.compile(r"^[0-9a-f]{7,40}$")


class ConfigError(RuntimeError):
    """A setting is missing or invalid."""


def default_policy_dir() -> Path:
    """data/policy-documents of the repository this package was installed from. The
    Docker image sets POLICY_DIR instead."""
    return Path(__file__).resolve().parents[4] / "data" / "policy-documents"


@dataclass(frozen=True)
class Settings:
    session_key: str = field(repr=False)
    """Signs the forms (DASHBOARD_SESSION_KEY)."""
    approval_service_url: str = DEFAULT_APPROVAL_SERVICE_URL
    audit_database_url: str | None = field(default=None, repr=False)
    """PostgreSQL as audit_reader. Without it no audit trail is shown."""
    secure_cookies: bool = True
    """Send the sign-in cookie over HTTPS only. Off only for http://localhost."""
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    policy_dir: Path = field(default_factory=default_policy_dir)
    service_urls: Mapping[str, str] = field(default_factory=dict)
    """The other services' addresses, by setting name (GATEWAY_URL and the rest),
    for the service health panel (US-22.3)."""
    build_sha: str | None = None
    """The commit the image was built from (BUILD_SHA). None for a development build."""

    def __post_init__(self) -> None:
        if len(self.session_key) < MIN_KEY_LENGTH:
            raise ConfigError(
                f"DASHBOARD_SESSION_KEY must be at least {MIN_KEY_LENGTH} characters long"
            )
        if not self.approval_service_url.startswith(("http://", "https://")):
            raise ConfigError(
                "APPROVAL_SERVICE_URL must start with http:// or https://"
            )
        if (
            self.audit_database_url is not None
            and not self.audit_database_url.startswith(("postgresql://", "postgres://"))
        ):
            raise ConfigError("AUDIT_READER_DATABASE_URL must start with postgresql://")
        if not 0 < self.timeout_seconds <= 30:
            raise ConfigError("DASHBOARD_TIMEOUT_SECONDS must be between 0 and 30")
        if not self.policy_dir.is_dir():
            raise ConfigError(f"POLICY_DIR {self.policy_dir} is not a folder")
        for name, url in self.service_urls.items():
            if name not in HEALTH_SETTINGS:
                raise ConfigError(f"{name} is not a service the dashboard checks")
            if not url.startswith(("http://", "https://")):
                raise ConfigError(f"{name} must start with http:// or https://")
        if self.build_sha is not None and not COMMIT.match(self.build_sha):
            raise ConfigError("BUILD_SHA must be a commit SHA")

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if environ is None else environ
        secure = env.get("DASHBOARD_SECURE_COOKIES", "true").strip().lower()
        if secure not in ("true", "false"):
            raise ConfigError("DASHBOARD_SECURE_COOKIES must be true or false")
        timeout = env.get("DASHBOARD_TIMEOUT_SECONDS", "")
        try:
            timeout_seconds = float(timeout) if timeout else DEFAULT_TIMEOUT_SECONDS
        except ValueError as exc:
            raise ConfigError("DASHBOARD_TIMEOUT_SECONDS must be a number") from exc
        policy_dir = env.get("POLICY_DIR")
        return cls(
            session_key=env.get("DASHBOARD_SESSION_KEY", ""),
            approval_service_url=env.get(
                "APPROVAL_SERVICE_URL", DEFAULT_APPROVAL_SERVICE_URL
            ),
            audit_database_url=env.get("AUDIT_READER_DATABASE_URL") or None,
            secure_cookies=secure == "true",
            timeout_seconds=timeout_seconds,
            policy_dir=Path(policy_dir) if policy_dir else default_policy_dir(),
            service_urls={
                name: env[name] for name in HEALTH_SETTINGS if env.get(name, "").strip()
            },
            build_sha=env.get("BUILD_SHA", "").strip() or None,
        )
