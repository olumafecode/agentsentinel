"""Staff tokens are signed, last eight hours, and are never accepted as another kind."""

from datetime import UTC, datetime, timedelta

import pytest

from approval_service.tokens import (
    STAFF_TOKEN_TTL,
    issue_staff_token,
    verify_staff_token,
)
from sentinel_contracts import issue_session_token
from sentinel_contracts.signing import TokenError, encode_signed

KEY = b"k" * 32
START = datetime(2027, 1, 15, 9, 0, tzinfo=UTC)


def test_a_token_names_the_member_of_staff_for_eight_hours():
    token, claims = issue_staff_token(key=KEY, staff_id="USRRAPP001", now=START)

    verified = verify_staff_token(token, key=KEY, now=START + timedelta(hours=7))
    assert token.startswith("st1.")
    assert verified == claims
    assert verified.staff_id == "USRRAPP001"
    assert verified.expires_at - verified.issued_at == STAFF_TOKEN_TTL
    assert "roles" not in verified.model_dump()


@pytest.mark.parametrize(
    ("moment", "code"),
    [
        (START + STAFF_TOKEN_TTL, "staff_token_expired"),
        (START - timedelta(minutes=1), "staff_token_not_yet_valid"),
    ],
)
def test_a_token_is_refused_outside_its_lifetime(moment, code):
    token, _ = issue_staff_token(key=KEY, staff_id="USRRAPP001", now=START)

    with pytest.raises(TokenError) as raised:
        verify_staff_token(token, key=KEY, now=moment)
    assert raised.value.code == code


def test_a_token_signed_with_another_key_or_changed_is_refused():
    token, _ = issue_staff_token(key=KEY, staff_id="USRRAPP001", now=START)
    version, payload, signature = token.split(".")

    for forged, code in (
        (token, "staff_token_signature_invalid"),
        (f"{version}.{payload}x.{signature}", "staff_token_signature_invalid"),
        ("st1.not-a-token", "staff_token_malformed"),
    ):
        key = b"x" * 32 if forged == token else KEY
        with pytest.raises(TokenError) as raised:
            verify_staff_token(forged, key=key, now=START)
        assert raised.value.code == code


def test_a_customer_session_token_is_not_a_staff_token():
    session = issue_session_token(
        key=KEY,
        session_id="SES-00000001",
        customer_id="CUS-000123",
        agent_id="AGT-001",
        task_type="refund_request",
        now=START.timestamp(),
    )

    with pytest.raises(TokenError) as raised:
        verify_staff_token(session, key=KEY, now=START)
    assert raised.value.code == "staff_token_version_unsupported"


@pytest.mark.parametrize(
    ("claims", "code"),
    [
        ({"issuer": "someone-else"}, "staff_token_issuer_invalid"),
        ({"expires_at_ms": 0}, "staff_token_lifetime_invalid"),
        ({"expires_at_ms": 10**13 * 2}, "staff_token_lifetime_invalid"),
        ({"staff_id": "AGT-001"}, "staff_token_malformed"),
        ({"roles": ["administrator"]}, "staff_token_malformed"),
    ],
)
def test_a_token_with_claims_it_should_not_have_is_refused(claims, code):
    issued = int(START.timestamp() * 1000)
    raw = {
        "staff_id": "USRRAPP001",
        "issuer": "approval-service",
        "issued_at_ms": issued,
        "expires_at_ms": issued + 60_000,
    } | claims

    with pytest.raises(TokenError) as raised:
        verify_staff_token(encode_signed("st1", raw, KEY), key=KEY, now=START)
    assert raised.value.code == code
