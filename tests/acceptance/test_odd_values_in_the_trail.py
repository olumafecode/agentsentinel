"""No request can make the audit trail look tampered with (US-29).

An agent chooses the values in its request, and the trail is append-only, so an event
that failed its own check would stay that way and hide a real change. Each request here
is sent as raw JSON to the real gateway, with the trail in PostgreSQL, and either has a
complete trail that verifies or is refused before anything is written.
"""

import json

import pytest

from sentinel_audit.completeness import check_completeness
from sentinel_audit.store import AuditStore
from sentinel_audit.verify import verify_chain, verify_tool_calls

LIMITS = (
    *("1e16", "-0.0", "1.0", "1E+2", "1e-7", "1.5e300", "5e-324"),
    *("1" * 400, '{"a": 1, "a": 2}', '[1e16, {"b": -0.0}]', "[" * 100 + "]" * 100),
    *(r'"\uffff"', r'"e\u0301"', '""', "null", "true"),
)
REFUSED = ("1e400", "-1e400", "NaN", r'"\ud800"', r'{"\ud800": 1}', "1" * 5_000)
TIMES = (
    *('"2027-01-01T00:00:00.123456789Z"', '"2027-01-01T00:00:00+14:00"', "1", "1e16"),
    *('"0001-01-01T00:00:00+14:00"', '"9999-12-31T23:59:59-12:00"'),
)


@pytest.fixture
def send(make_stack, audit_database):
    """Send one lookup with ``value``, as JSON text, in a field of the request or of its
    arguments; return the answer and the trail."""
    store = AuditStore.connect(audit_database, wait=True)
    stack = make_stack(audit=store)

    def post(value, field=None):
        body, headers = stack.action(
            "get_transactions", {"customer_id": "CUS-000123", "limit": "HERE"}
        )
        if field:
            body = body | {"arguments": {"customer_id": "CUS-000123"}, field: "HERE"}
            body["provenance_labels"] = {"customer_id": "system"}
        answer = stack.gateway.post(
            "/v1/actions/evaluate",
            content=json.dumps(body).replace('"HERE"', value),
            headers=headers | {"Content-Type": "application/json"},
        )
        return answer, store

    yield post
    store.close()


def assert_untouched(store, actions):
    assert verify_chain(store.events()).problems == ()
    assert verify_tool_calls(store.tool_calls()).problems == ()
    report = check_completeness(store.events())
    assert report.ok, report.incomplete
    assert report.actions == actions


def test_an_odd_value_never_breaks_the_chain(send):
    for value in LIMITS:
        answer, store = send(value)
        assert answer.status_code == 200, value
    assert_untouched(store, len(LIMITS))


def test_an_odd_field_never_breaks_the_chain(send):
    for value in TIMES:
        answer, store = send(value, "requested_at")
        assert answer.status_code == 200, value
    for field in ("tool_name", "session_id", "something_else"):
        answer, store = send("1e16", field)
        assert answer.json()["decision"]["decision"] == "BLOCK"
    assert_untouched(store, len(TIMES) + 3)


def test_a_value_that_cannot_be_written_is_refused_before_the_trail(send):
    for value in REFUSED:
        answer, store = send(value)
        assert answer.status_code == 400, value
        assert answer.json()["error"]["code"] == "invalid_json"
    assert_untouched(store, 0)
