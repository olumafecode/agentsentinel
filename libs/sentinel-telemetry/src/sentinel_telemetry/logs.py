"""One JSON object for each thing a service logs (US-09.4, ADR-029).

    {"time": "2027-01-04T15:00:00.123Z", "level": "INFO", "service": "gateway",
     "message": "ALLOW get_customer for 3f2b... (agent AGT-001): WITHIN_POLICY",
     "correlation_id": "3f2b...", "trace_id": "9c1a...", "logger": "sentinel_gateway"}

Every service writes them to standard output, in every environment, so Docker, k3d and
Render show the same lines. ``about`` puts the correlation ID on each line, and a line
written inside a trace has its trace ID. A request's line also has its method, path and
status.

A line holds identifiers and outcomes, never what a customer or a member of staff
wrote. That does not depend on each message being careful: here, an exception is
replaced by its type, customer, account, transaction and dispute numbers are hidden,
and a request's query string is left out. JSON also keeps a line one line, so text an
agent chose cannot pass for a line of its own.
"""

import json
import logging
import re
import sys
import traceback
from collections.abc import Collection
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sentinel_telemetry.tracing import note, trace_id

OURS = (
    *("approval_service", "dashboard", "demo_bank_api"),
    *("rag_service", "risk_engine", "sentinel_gateway", "sentinel_telemetry"),
)
"""The loggers whose INFO lines are kept. Other packages' would tell of every call an
HTTP client makes; their warnings and errors are kept."""
ACCESS = "uvicorn.access"
NUMBERS = re.compile(
    r"\b(CUS|ACC|TXN|DSP)(?:[-\u2010-\u2015]|\\u201[0-5])\d+", re.IGNORECASE
)
"""A customer, account, transaction or dispute number, also with the other dashes a
language model writes, as they are or escaped."""
STACK_FRAMES = 8
CAUSES = 4

_correlation_id: ContextVar[str | None] = ContextVar("correlation_id", default=None)


def about(correlation_id: str) -> None:
    """Name the action this work is about: on every line logged from here on, and on
    the current span. It lasts for the rest of the request, or of the context a
    background job runs in (``contextvars.copy_context``)."""
    _correlation_id.set(correlation_id)
    note(correlation_id=correlation_id)


def write_json_lines(service: str, quiet: Collection[str]) -> None:
    """Replace uvicorn's own log format with JSON lines, for its lines and the
    service's. ``quiet`` paths are logged only when they fail.

    Uvicorn sets its loggers up before it loads the service. Without that, as in a
    test or a command, nothing is changed.
    """
    replaced = [
        logger
        for logger in (logging.getLogger("uvicorn"), logging.getLogger(ACCESS))
        if logger.handlers
    ]
    if not replaced:
        return
    for logger in replaced:
        logger.handlers.clear()
        logger.propagate = True
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonLines(service))
    handler.addFilter(NotRoutine(quiet))
    root = logging.getLogger()
    root.addHandler(handler)
    root.setLevel(logging.WARNING)
    for name in OURS:
        logging.getLogger(name).setLevel(logging.INFO)


class NotRoutine(logging.Filter):
    """Leaves out the requests nobody needs a line for: health checks, and the
    questions one service asks another every few seconds, unless they fail."""

    def __init__(self, quiet: Collection[str]) -> None:
        super().__init__()
        self._quiet = frozenset(quiet)

    def filter(self, record: logging.LogRecord) -> bool:
        request = _request(record)
        return (
            request is None
            or request["path"] not in self._quiet
            or request["status"] >= 400
        )


class JsonLines(logging.Formatter):
    """Formats a record as one line of JSON."""

    def __init__(self, service: str) -> None:
        super().__init__()
        self._service = service

    def format(self, record: logging.LogRecord) -> str:
        time = datetime.fromtimestamp(record.created, UTC)
        line = {
            "time": time.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "level": record.levelname,
            "service": self._service,
            "message": message(record),
            **facts(record),
        }
        if found := trace_id():
            line["trace_id"] = found
        return json.dumps(line)


def message(record: logging.LogRecord) -> str:
    """What the record says, without what a log may not hold."""
    if request := _request(record):
        return f"{request['method']} {request['path']} {request['status']}"
    args = record.args
    if isinstance(args, dict):
        args = {name: _safe(value) for name, value in args.items()}
    elif args:
        args = tuple(_safe(value) for value in args)
    text = str(_safe(record.msg))
    return _hide(text % args if args else text).rstrip()


def facts(record: logging.LogRecord) -> dict[str, Any]:
    """What is known about the record besides its message."""
    found: dict[str, Any] = {}
    if correlation_id := _correlation_id.get():
        found["correlation_id"] = correlation_id
    if request := _request(record):
        found.update(request)
    exc = record.exc_info[1] if isinstance(record.exc_info, tuple) else None
    if exc is not None:
        found["error"] = error_name(exc)
        found["stack"] = _stack(exc)
    found["logger"] = record.name
    return found


def error_name(exc: BaseException) -> str:
    """An exception's type and the types that led to it, without their messages, which
    can quote a customer's details: ``BankUnavailable from ConnectError``."""
    names: list[str] = []
    found: BaseException | None = exc
    while found is not None and len(names) < CAUSES:
        name = type(found).__name__
        # An HTTP client gives its own exception the name of the one below it.
        if name not in names:
            names.append(name)
        found = found.__cause__ or (
            None if found.__suppress_context__ else found.__context__
        )
    return " from ".join(names)


def _safe(value: Any) -> Any:
    return error_name(value) if isinstance(value, BaseException) else value


def _hide(text: str) -> str:
    return NUMBERS.sub(lambda found: f"{found[1].upper()}-***", text)


def _stack(exc: BaseException) -> list[str]:
    """Where it happened, innermost last, without the source lines."""
    return [
        f"{'/'.join(Path(frame.filename).parts[-2:])}:{frame.lineno} in {frame.name}"
        for frame in traceback.extract_tb(exc.__traceback__)[-STACK_FRAMES:]
    ]


def _request(record: logging.LogRecord) -> dict[str, Any] | None:
    """The request one of uvicorn's access lines is about, without its query string
    and without the caller's address."""
    if record.name != ACCESS or not isinstance(record.args, tuple):
        return None
    _, method, path, _, status = record.args
    return {
        "method": str(method),
        "path": _hide(str(path).partition("?")[0]),
        "status": int(str(status)),
    }
