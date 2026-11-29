"""The gateway's history from the PostgreSQL audit trail (US-04.4, ADR-018).

With AUDIT_DATABASE_URL set, the risk engine and the velocity limits see the actions
before each one as the audit trail in PostgreSQL holds them. Here the refund burst
of UC-06 is caught with that trail, and the history read from PostgreSQL is the
same as the one read from the same records in memory, which the other tests use.

Needs PostgreSQL (AUDIT_TEST_DATABASE_URL); skipped without it.
"""

import uuid
from datetime import UTC, datetime

from sentinel_audit.store import AuditStore
from sentinel_contracts import AuditRecord, ProtectedActionRequest
from sentinel_gateway.history import RecordedHistory, StoreHistory

REFUND = {
    "account_id": "ACC-00000123",
    "amount": "10.00",
    "original_transaction_id": "TXN-0000004567",
    "reason": "Partial refund",
}
TYPED = {
    "account_id": "system",
    "amount": "trusted_user_input",
    "original_transaction_id": "system",
    "reason": "trusted_user_input",
}


def as_record(event):
    """A stored event as the record the gateway wrote."""
    return AuditRecord(
        correlation_id=event.correlation_id,
        event_type=event.event_type,
        actor=event.actor,
        decision=event.decision,
        policy_version=event.policy_version,
        model_version=event.model_version,
        payload=event.payload,
        created_at=event.created_at,
    )


def test_a_burst_is_caught_with_the_trail_in_postgresql(make_stack, audit_database):
    store = AuditStore.connect(audit_database, wait=True)
    try:
        stack = make_stack(audit=store)
        session = stack.sign_in(task="refund_request")
        stack.propose(
            "get_transactions",
            {"customer_id": "CUS-000123", "limit": 5},
            session=session,
            task="refund_request",
            provenance={"customer_id": "system"},
        )

        decisions = [
            stack.propose(
                "issue_refund",
                REFUND,
                session=session,
                task="refund_request",
                provenance=TYPED,
            ).json()["decision"]
            for _ in range(5)
        ]

        assert [d["decision"] for d in decisions] == ["ALLOW"] * 4 + ["BLOCK"]
        assert decisions[4]["reason_codes"] == ["HIGH_RISK"]

        now = datetime.now(UTC)
        session_id, _ = session
        following = ProtectedActionRequest(
            correlation_id=str(uuid.uuid4()),
            session_id=session_id,
            agent_id="AGT-001",
            customer_scope="CUS-000123",
            task_type="refund_request",
            tool_name="issue_refund",
            arguments=REFUND,
            provenance_labels=TYPED,
            requested_at=now,
        )
        trail = [as_record(event) for event in store.events()]
        from_postgresql = StoreHistory(store).activity(
            following, agent_id="AGT-001", now=now
        )
        from_memory = RecordedHistory(lambda: trail).activity(
            following, agent_id="AGT-001", now=now
        )

        assert from_postgresql == from_memory
        assert [p.tool_name for p in from_postgresql.recent] == [
            "get_transactions",
            *["issue_refund"] * 5,
        ]
        assert [p.decision.value for p in from_postgresql.recent][-1] == "BLOCK"
        assert from_postgresql.agent_last_minute == {
            "get_transactions": 1,
            "issue_refund": 5,
        }
    finally:
        store.close()
