"""The sign-in cookie, form tokens, form bodies and the headers on every page.

- The staff token from the approval service is kept in a cookie scripts cannot read
  (HttpOnly), sent only to this site (SameSite=Strict) and, outside
  http://localhost, only over HTTPS (Secure).
- Every form carries a token derived from the signed-in token with
  DASHBOARD_SESSION_KEY; the sign-in form, used before there is a token, carries a
  random one also kept in a cookie. A form without the right token is refused, so a
  page on another site cannot act in a member of staff's name.
- Pages use no scripts, and the Content-Security-Policy allows none.
"""

import hashlib
import hmac
import secrets
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any
from urllib.parse import parse_qs

from fastapi import Request

SESSION_COOKIE = "agentsentinel_staff"
SIGN_IN_COOKIE = "agentsentinel_sign_in"
MAX_FORM_BYTES = 16 * 1024
HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'self'; img-src 'self'; form-action 'self'; "
        "frame-ancestors 'none'; base-uri 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


class FormRefused(Exception):
    """A form that is too large, malformed, or without the right token."""


def form_token(key: str, staff_token: str) -> str:
    """The token every form of a signed-in member of staff carries."""
    return hmac.new(
        key.encode("utf-8"), f"form:{staff_token}".encode(), hashlib.sha256
    ).hexdigest()


def new_sign_in_token() -> str:
    return secrets.token_urlsafe(32)


def same(expected: str, given: str | None) -> bool:
    return given is not None and hmac.compare_digest(expected, given)


async def read_form(request: Request) -> dict[str, list[str]]:
    """A URL-encoded form body, at most 16 KB."""
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > MAX_FORM_BYTES:
        raise FormRefused("the form is too large")
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_FORM_BYTES:
            raise FormRefused("the form is too large")
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise FormRefused("the form is not text") from exc
    return parse_qs(text, keep_blank_values=True, max_num_fields=50)


def first(form: dict[str, list[str]], name: str) -> str:
    values = form.get(name)
    return values[0].strip() if values else ""


class SecurityHeaders:
    """Adds HEADERS to every response."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(
        self,
        scope: MutableMapping[str, Any],
        receive: Callable[[], Awaitable[MutableMapping[str, Any]]],
        send: Callable[[MutableMapping[str, Any]], Awaitable[None]],
    ) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def with_headers(message: MutableMapping[str, Any]) -> None:
            if message["type"] == "http.response.start":
                present = {name.lower() for name, _ in message.get("headers", [])}
                message.setdefault("headers", [])
                for name, value in HEADERS.items():
                    if name.lower().encode() not in present:
                        message["headers"].append(
                            (name.lower().encode(), value.encode())
                        )
            await send(message)

        await self.app(scope, receive, with_headers)
