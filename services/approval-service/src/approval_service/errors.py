"""Errors the service answers with."""

from collections.abc import Mapping


class ServiceError(Exception):
    """A request the service refuses. Answered as
    ``{"error": {"code": ..., "message": ...}}`` with ``status_code``, the same form
    as the other services' errors."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.headers = dict(headers or {})


class StoreUnavailable(RuntimeError):
    """The database did not answer. Answered with 503, so the caller can try again."""
