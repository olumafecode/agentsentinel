"""Settings read from environment variables.

The two keys have no default: APPROVAL_SERVICE_KEY, which the gateway sends with every
call, and STAFF_TOKEN_KEY, which signs staff sign-in tokens. Without
APPROVAL_DATABASE_URL the service keeps everything in memory, which suits tests and a
quick look on a developer's machine; anything held there is lost when it stops.
"""

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field

from sentinel_contracts.approvals import (
    DEFAULT_LAPSE_MINUTES,
    MAX_LAPSE_MINUTES,
    MIN_LAPSE_MINUTES,
)

MIN_KEY_LENGTH = 32
STAFF_PASSWORD_PREFIX = "STAFF_PASSWORD_"
_STAFF_PASSWORD = re.compile(rf"^{STAFF_PASSWORD_PREFIX}(USR[A-Z]{{2,5}}\d{{3}})$")


class ConfigError(RuntimeError):
    """A setting is missing or invalid."""


@dataclass(frozen=True)
class Settings:
    service_key: str = field(repr=False)
    """Shared with the gateway, which sends it in X-Service-Key."""
    staff_token_key: str = field(repr=False)
    """Signs the tokens staff get when they sign in."""
    database_url: str | None = field(default=None, repr=False)
    """PostgreSQL with the approvals schema. Without it, everything is kept in memory."""
    lapse_minutes: int = DEFAULT_LAPSE_MINUTES
    """How long a held action waits for a decision, until an administrator or an
    auditor sets another time; the time they set is kept and wins from then on."""
    staff_passwords: Mapping[str, str] = field(default_factory=dict, repr=False)
    """First passwords of the seeded staff, by staff ID. Used only in memory, where
    the staff are created when the service starts."""

    def __post_init__(self) -> None:
        for name, value in (
            ("APPROVAL_SERVICE_KEY", self.service_key),
            ("STAFF_TOKEN_KEY", self.staff_token_key),
        ):
            if len(value) < MIN_KEY_LENGTH:
                raise ConfigError(
                    f"{name} must be at least {MIN_KEY_LENGTH} characters long"
                )
        if self.service_key == self.staff_token_key:
            raise ConfigError("APPROVAL_SERVICE_KEY and STAFF_TOKEN_KEY must differ")
        if self.database_url is not None and not self.database_url.startswith(
            ("postgresql://", "postgres://")
        ):
            raise ConfigError("APPROVAL_DATABASE_URL must start with postgresql://")
        if not MIN_LAPSE_MINUTES <= self.lapse_minutes <= MAX_LAPSE_MINUTES:
            raise ConfigError(
                f"APPROVAL_LAPSE_MINUTES must be between {MIN_LAPSE_MINUTES} and "
                f"{MAX_LAPSE_MINUTES}"
            )

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if environ is None else environ
        lapse = env.get("APPROVAL_LAPSE_MINUTES", "")
        try:
            lapse_minutes = int(lapse) if lapse else DEFAULT_LAPSE_MINUTES
        except ValueError as exc:
            raise ConfigError("APPROVAL_LAPSE_MINUTES must be a whole number") from exc
        return cls(
            service_key=env.get("APPROVAL_SERVICE_KEY", ""),
            staff_token_key=env.get("STAFF_TOKEN_KEY", ""),
            database_url=env.get("APPROVAL_DATABASE_URL") or None,
            lapse_minutes=lapse_minutes,
            staff_passwords=staff_passwords(env),
        )


def staff_passwords(env: Mapping[str, str]) -> dict[str, str]:
    """The STAFF_PASSWORD_<staff ID> settings that have a value, by staff ID."""
    passwords = {}
    for name, value in env.items():
        match = _STAFF_PASSWORD.match(name)
        if match and value:
            passwords[match.group(1)] = value
    return passwords
