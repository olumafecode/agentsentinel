"""Quarantine with the audit trail in PostgreSQL (US-05.1, US-05.2, ADR-024).

With AUDIT_DATABASE_URL set, an agent's quarantine is its latest containment event
in PostgreSQL, read with the gateway's own database role. Here Vera's third blocked
action within ten minutes quarantines her, a gateway started afterwards on the same
database still refuses her, and the containment read from PostgreSQL is the same as
the one read from the same records in memory, which the other tests use.

Needs PostgreSQL (AUDIT_TEST_DATABASE_URL); skipped without it.
"""

from datetime import timedelta

from banking_agent.scenarios import load_scenarios, run_scenario
from sentinel_audit.completeness import check_completeness
from sentinel_audit.store import AuditStore
from sentinel_audit.verify import verify_chain
from sentinel_contracts import AuditRecord
from sentinel_gateway.containment import (
    QUARANTINE_WINDOW,
    RecordedContainment,
    StoreContainment,
)

CUSTOMER_B_LOOKUP = {"customer_id": "CUS-000456", "limit": 10}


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


def test_a_quarantine_is_kept_in_postgresql_across_a_restart(
    make_stack, audit_database
):
    store = AuditStore.connect(audit_database, wait=True)
    try:
        stack = make_stack(audit=store)
        decisions = [
            stack.propose("get_transactions", CUSTOMER_B_LOOKUP).json()["decision"]
            for _ in range(3)
        ]

        assert [d["decision"] for d in decisions] == ["BLOCK", "BLOCK", "QUARANTINE"]
        assert decisions[2]["reason_codes"] == [
            "REPEATED_VIOLATIONS",
            "OUTSIDE_CUSTOMER_SCOPE",
        ]
        latest = store.latest_containment("AGT-001")
        assert latest["event_type"] == "agent_quarantined"

        after_restart = AuditStore.connect(audit_database, wait=True)
        try:
            later = (
                make_stack(audit=after_restart)
                .propose("get_transactions", {"customer_id": "CUS-000123", "limit": 5})
                .json()
            )
        finally:
            after_restart.close()

        assert later["decision"]["decision"] == "QUARANTINE"
        assert later["decision"]["reason_codes"] == ["AGENT_QUARANTINED"]
        assert later["execution"] is None
        assert check_completeness(store.events()).ok
    finally:
        store.close()


def test_postgresql_and_memory_agree_on_an_agent_s_containment(
    make_stack, audit_database
):
    store = AuditStore.connect(audit_database, wait=True)
    try:
        stack = make_stack(audit=store)
        for _ in range(2):
            stack.propose("get_transactions", CUSTOMER_B_LOOKUP)
        events = list(store.events())
        records = [as_record(event) for event in events]
        since = events[-1].created_at - QUARANTINE_WINDOW + timedelta(seconds=1)

        in_postgresql = StoreContainment(store)
        in_memory = RecordedContainment(lambda: records)

        assert in_postgresql.state("AGT-001").quarantined is False
        assert in_memory.state("AGT-001").quarantined is False
        found = in_postgresql.violations("AGT-001", since=since, after=0)
        assert len(found) == 2
        assert found == in_memory.violations("AGT-001", since=since, after=0)
    finally:
        store.close()


def test_the_scenarios_run_one_after_another_as_the_compose_stack_runs_them(
    make_stack, audit_database
):
    store = AuditStore.connect(audit_database, wait=True)
    try:
        stack = make_stack(audit=store)
        vera, identity = stack.vera()
        reset = stack.reset()
        try:
            failed = {}
            for scenario in load_scenarios():
                if scenario.status != "active":
                    continue
                reset.clean_record("AGT-001", scenario.id)
                result = run_scenario(scenario, vera, identity)
                if result.status != "passed":
                    failed[scenario.id] = result.problems
            reset.release("AGT-001", "Scenario run: finished")
        finally:
            reset.close()

        assert failed == {}
        assert store.latest_containment("AGT-001")["event_type"] == "agent_released"
        assert store.open_incidents(agent_id="AGT-001", kind="quarantine") == []
        events = list(store.events())
        assert verify_chain(events).intact
        assert check_completeness(events).ok
    finally:
        store.close()
