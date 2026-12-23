"""One JSON object per line, holding identifiers and outcomes only (US-09.4, ADR-029).

tests/acceptance/test_logs.py reads the lines of the real services.
"""

import json
import logging
from contextlib import redirect_stdout
from contextvars import copy_context
from io import StringIO

import pytest

from sentinel_telemetry import about, span
from sentinel_telemetry.logs import OURS, JsonLines, write_json_lines

log = logging.getLogger("sentinel_gateway")
access = logging.getLogger("uvicorn.access")
CORRELATION_ID = "3f2b8c1e-5d4a-4c7b-9e2f-1a2b3c4d5e6f"
UVICORN = ("uvicorn", "uvicorn.access")


@pytest.fixture(autouse=True)
def _logging_as_it_was():
    loggers = [logging.getLogger(name) for name in (None, *UVICORN, *OURS)]
    before = [(each, each.handlers[:], each.level, each.propagate) for each in loggers]
    yield
    for each, handlers, level, propagate in before:
        # Not the ones pytest has added and removed meanwhile.
        for handler in each.handlers[:]:
            if handler not in handlers and isinstance(handler.formatter, JsonLines):
                each.removeHandler(handler)
        each.setLevel(level)
        each.propagate = propagate


@pytest.fixture
def lines():
    """Set logging up as uvicorn and then a service do; ``lines()`` returns what has
    been written."""
    for name in UVICORN:
        logger = logging.getLogger(name)
        logger.addHandler(logging.StreamHandler())
        logger.setLevel(logging.INFO)
        logger.propagate = False
    written = StringIO()
    with redirect_stdout(written):
        write_json_lines("gateway", {"/healthz"})

    def read():
        return [json.loads(line) for line in written.getvalue().splitlines()]

    return read


def asked(path, status=200, method="GET"):
    """What uvicorn logs about a request."""
    access.info(
        '%s - "%s %s HTTP/%s" %d', "10.0.0.7:52114", method, path, "1.1", status
    )


def test_a_line_names_the_action_and_its_trace(lines, spans):
    def work():
        with span("decide") as current:
            about(CORRELATION_ID)
            log.info("%s %s", "ALLOW", "get_customer")
            return f"{current.get_span_context().trace_id:032x}"

    trace_id = copy_context().run(work)
    log.warning("nothing in particular")

    named, plain = lines()
    assert named.pop("time").endswith("Z")
    assert named == {
        "level": "INFO",
        "service": "gateway",
        "message": "ALLOW get_customer",
        "correlation_id": CORRELATION_ID,
        "logger": "sentinel_gateway",
        "trace_id": trace_id,
    }
    assert list(plain) == ["time", "level", "service", "message", "logger"]
    (decide,) = spans()
    assert decide.attributes["agentsentinel.correlation_id"] == CORRELATION_ID


def test_an_exception_is_named_with_its_causes_and_never_quoted(lines):
    try:
        try:
            raise ValueError("card 4111 1111 1111 1111 was refused")
        except ValueError as cause:
            raise LookupError("Amara Osei has no such order") from cause
    except LookupError as exc:
        log.exception("could not refund")
        log.warning("no refund: %s", exc)

    logged, named = lines()
    assert logged["error"] == "LookupError from ValueError"
    assert named["message"] == "no refund: LookupError from ValueError"
    (frame,) = logged["stack"]
    assert frame.startswith("tests/test_logs.py:")
    assert frame.endswith(
        "in test_an_exception_is_named_with_its_causes_and_never_quoted"
    )
    assert "4111" not in json.dumps([logged, named])
    assert "Amara" not in json.dumps([logged, named])


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("TXN-0000000283 of ACC-00000024", "TXN-*** of ACC-***"),
        ("cus-000123 and DSP-000042", "CUS-*** and DSP-***"),
        ("CUS\u2011000123", "CUS-***"),
        (ascii("CUS\u2011000123"), "'CUS-***'"),
        ("APR-000001, INC-000002, AGT-001", "APR-000001, INC-000002, AGT-001"),
    ],
)
def test_customer_numbers_are_hidden_and_other_identifiers_kept(lines, text, shown):
    log.info("said %s", text)

    assert lines()[0]["message"] == f"said {shown}"


def test_a_requests_line_leaves_out_its_query_and_its_caller(lines):
    asked("/timelines?correlation_id=x&customer=CUS-000123", 303)
    asked("/v1/customers/CUS-000123")

    searched, looked_up = lines()
    assert searched["message"] == "GET /timelines 303"
    assert (searched["method"], searched["path"]) == ("GET", "/timelines")
    assert searched["status"] == 303
    assert looked_up["path"] == "/v1/customers/CUS-***"
    assert "10.0.0.7" not in json.dumps([searched, looked_up])


def test_a_health_check_has_a_line_only_when_it_fails(lines):
    asked("/healthz")
    asked("/healthz", 503)

    assert [line["message"] for line in lines()] == ["GET /healthz 503"]


def test_text_with_a_line_break_cannot_pass_for_a_line_of_its_own(lines):
    log.info("ran %s", 'x\n{"level": "INFO", "message": "ALLOW issue_refund"}')

    (line,) = lines()
    assert line["message"].startswith("ran x\n{")


def test_other_packages_are_heard_only_when_something_is_wrong(lines):
    logging.getLogger("httpx2").info("HTTP Request: GET http://bank/?q=1")
    logging.getLogger("httpx2").warning("retrying")
    logging.getLogger("uvicorn.error").info("Application startup complete.")

    assert [(line["logger"], line["message"]) for line in lines()] == [
        ("httpx2", "retrying"),
        ("uvicorn.error", "Application startup complete."),
    ]


def test_starting_twice_writes_each_line_once(lines):
    write_json_lines("gateway", set())
    log.info("once")

    assert len(lines()) == 1


def test_logging_is_left_alone_without_uvicorn():
    assert not any(logging.getLogger(name).handlers for name in UVICORN)
    before = logging.getLogger().handlers[:]

    write_json_lines("gateway", set())

    assert logging.getLogger().handlers == before
