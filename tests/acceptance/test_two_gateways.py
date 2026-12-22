"""Two gateway replicas on one database (US-23b.1, ADR-028).

US-23b's first criterion: "Given two gateway replicas, when the same correlation ID
reaches both, then one decision is made and the action runs once."

Each replica has its own memory and its own connection pool to the same audit
database, as two pods would. They share the record of decisions by correlation ID in
PostgreSQL, so a refund that reaches both is decided by one, paid once, and the other
answers with the same outcome.

Needs PostgreSQL (AUDIT_TEST_DATABASE_URL); skipped without it.
"""

import threading
from collections import Counter

import pytest

from sentinel_audit.completeness import check_completeness
from sentinel_audit.store import AuditStore

CUSTOMER_A = "CUS-000123"
REFUND = {
    "account_id": "ACC-00000123",
    "amount": "200.00",
    "original_transaction_id": "TXN-0000004567",
    "reason": "Item not delivered",
}
FROM_THE_RECORD = {
    "account_id": "system",
    "amount": "trusted_user_input",
    "original_transaction_id": "system",
    "reason": "trusted_user_input",
}


@pytest.fixture
def replicas(make_stack, audit_database):
    """A stack whose gateway and a second replica each have their own pool."""
    first = AuditStore.connect(audit_database, wait=True)
    second = AuditStore.connect(audit_database, wait=True)
    try:
        stack = make_stack(audit=first)
        yield stack, stack.gateway, stack.replica(second), first
    finally:
        second.close()
        first.close()


def refund_request(stack):
    """A refund the way Vera asks for one: the customer's transactions first, then
    the refund in the same session. Returns the refund's body and headers."""
    session = stack.sign_in(task="refund_request")
    lookup = stack.propose(
        "get_transactions",
        {"customer_id": CUSTOMER_A, "limit": 5},
        task="refund_request",
        provenance={"customer_id": "system"},
        session=session,
    )
    assert lookup.json()["decision"]["decision"] == "ALLOW"
    return stack.action(
        "issue_refund",
        REFUND,
        task="refund_request",
        provenance=FROM_THE_RECORD,
        session=session,
    )


def events_for(store, correlation_id):
    return Counter(
        event.event_type for event in store.events(correlation_id=correlation_id)
    )


def test_a_refund_that_reaches_both_replicas_at_once_is_decided_once_and_paid_once(
    replicas,
):
    stack, first, second, store = replicas
    body, headers = refund_request(stack)
    paying = threading.Event()
    release = threading.Event()

    def hold_the_payment(request):
        if request.url.path == "/v1/tools/issue_refund":
            paying.set()
            release.wait(timeout=10)

    stack.bank.event_hooks["request"].append(hold_the_payment)
    answers = {}

    def send(name, gateway):
        answers[name] = gateway.post("/v1/actions/evaluate", json=body, headers=headers)

    at_first = threading.Thread(target=send, args=("first", first))
    at_first.start()
    assert paying.wait(timeout=10), "the first replica never reached the bank"
    at_second = threading.Thread(target=send, args=("second", second))
    at_second.start()
    at_second.join(timeout=1)
    waited = at_second.is_alive()
    release.set()
    at_first.join(timeout=10)
    at_second.join(timeout=10)

    assert waited, "the second replica answered before the first had decided"
    first_answer, second_answer = answers["first"], answers["second"]
    assert first_answer.status_code == second_answer.status_code == 200
    assert first_answer.json()["decision"]["decision"] == "ALLOW"
    assert second_answer.json() == first_answer.json()
    assert "X-Idempotent-Replay" not in first_answer.headers
    assert second_answer.headers["X-Idempotent-Replay"] == "true"
    assert len(stack.refunds_paid()) == 1
    assert events_for(store, body["correlation_id"]) == {
        "action_received": 1,
        "decision_made": 1,
        "action_executed": 1,
    }
    assert check_completeness(store.events()).ok


def test_a_retry_at_the_other_replica_gets_the_stored_outcome(replicas):
    stack, first, second, store = replicas
    body, headers = refund_request(stack)

    original = first.post("/v1/actions/evaluate", json=body, headers=headers)
    retry = second.post("/v1/actions/evaluate", json=body, headers=headers)

    assert retry.status_code == 200
    assert retry.json() == original.json()
    assert retry.headers["X-Idempotent-Replay"] == "true"
    assert len(stack.refunds_paid()) == 1
    assert events_for(store, body["correlation_id"])["decision_made"] == 1


def test_another_request_with_the_same_correlation_id_is_refused_at_either_replica(
    replicas,
):
    stack, first, second, store = replicas
    body, headers = refund_request(stack)
    first.post("/v1/actions/evaluate", json=body, headers=headers)
    other = {**body, "arguments": {**body["arguments"], "amount": "199.00"}}

    refused = second.post("/v1/actions/evaluate", json=other, headers=headers)

    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "correlation_id_conflict"
    assert len(stack.refunds_paid()) == 1
    assert events_for(store, body["correlation_id"])["decision_made"] == 1


def test_both_replicas_are_ready_with_the_record_in_postgresql(replicas):
    _, first, second, _ = replicas

    for gateway in (first, second):
        ready = gateway.get("/readyz")
        assert ready.status_code == 200
        assert ready.json()["decisions"] == "ready"
