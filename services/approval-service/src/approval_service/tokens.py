"""Signed staff tokens.

A member of staff who signs in gets a token, ``st1.<payload>.<signature>``, signed like
the execution and session tokens (sentinel_contracts.signing) but with its own key,
STAFF_TOKEN_KEY, and its own version prefix, so no other token is accepted as one. It
names the member of staff and lasts eight hours. It carries no roles: the service
reads them from the store on every call, so a change an administrator makes, or
disabling the account, takes effect at once. Times are in milliseconds, so a token
issued before a sign-out can be told apart from one issued just after.
"""

from datetime import UTC, datetime, timedelta

from pydantic import Field, StrictInt, ValidationError

from sentinel_contracts.actions import Contract
from sentinel_contracts.identifiers import StaffId
from sentinel_contracts.signing import (
    CLOCK_SKEW_SECONDS,
    TokenError,
    decode_signed,
    encode_signed,
)

STAFF_TOKEN_VERSION = "st1"
STAFF_ISSUER = "approval-service"
STAFF_TOKEN_TTL = timedelta(hours=8)


class StaffClaims(Contract):
    staff_id: StaffId
    issuer: str
    issued_at_ms: StrictInt = Field(description="Unix time in milliseconds")
    expires_at_ms: StrictInt = Field(description="Unix time in milliseconds")

    @property
    def issued_at(self) -> datetime:
        return _from_ms(self.issued_at_ms)

    @property
    def expires_at(self) -> datetime:
        return _from_ms(self.expires_at_ms)


def issue_staff_token(
    *, key: bytes, staff_id: str, now: datetime
) -> tuple[str, StaffClaims]:
    """A token for ``staff_id``, valid for eight hours from ``now``, with its claims."""
    issued = _to_ms(now)
    claims = StaffClaims(
        staff_id=staff_id,
        issuer=STAFF_ISSUER,
        issued_at_ms=issued,
        expires_at_ms=issued + _to_ms_delta(STAFF_TOKEN_TTL),
    )
    token = encode_signed(STAFF_TOKEN_VERSION, claims.model_dump(mode="json"), key)
    return token, claims


def verify_staff_token(token: str, *, key: bytes, now: datetime) -> StaffClaims:
    """Check a staff token and return its claims.

    Raises TokenError, with a code starting ``staff_token_``, when the token is
    malformed, signed with another key, issued by someone else, not yet valid or
    expired. Whether the member of staff may still act is for the caller to check.
    """
    raw = decode_signed(
        token, version=STAFF_TOKEN_VERSION, key=key, prefix="staff_token"
    )
    try:
        claims = StaffClaims.model_validate(raw)
    except ValidationError as exc:
        raise TokenError(
            "staff_token_malformed", "the staff token claims are incomplete"
        ) from exc
    current = _to_ms(now)
    if claims.issuer != STAFF_ISSUER:
        raise TokenError(
            "staff_token_issuer_invalid", "the staff token was issued by someone else"
        )
    lifetime = claims.expires_at_ms - claims.issued_at_ms
    if not 0 < lifetime <= _to_ms_delta(STAFF_TOKEN_TTL):
        raise TokenError(
            "staff_token_lifetime_invalid", "the staff token lifetime is not allowed"
        )
    if claims.issued_at_ms > current + CLOCK_SKEW_SECONDS * 1000:
        raise TokenError(
            "staff_token_not_yet_valid", "the staff token is not valid yet"
        )
    if current >= claims.expires_at_ms:
        raise TokenError(
            "staff_token_expired", "the staff token has expired; sign in again"
        )
    return claims


def _to_ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


def _to_ms_delta(delta: timedelta) -> int:
    return int(delta.total_seconds() * 1000)


def _from_ms(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, tz=UTC)
