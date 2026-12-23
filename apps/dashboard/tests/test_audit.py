"""Reading the audit trail from PostgreSQL as audit_reader (needs AUDIT_TEST_DATABASE_URL)."""

import uuid
from datetime import UTC, datetime, timedelta
from itertools import pairwise

import pytest
from psycopg.conninfo import make_conninfo

from approval_service.staff import SEED_STAFF
from dashboard.audit import (
    AuditRow,
    AuditUnavailable,
    MemoryAuditReader,
    PostgresAuditReader,
)
from dashboard.config import Settings
from sentinel_audit.store import AuditStore
from sentinel_contracts import AuditEventType, AuditRecord, build_timeline
from sentinel_contracts.timeline import MAX_STEPS

ADMIN = SEED_STAFF[3].staff_id
START = datetime(2027, 1, 15, 9, 0, tzinfo=UTC)


@pytest.fixture
def trail(audit_database):
    """Records events as the gateway does; returns the new events' correlation IDs."""
    store = AuditStore.connect(audit_database["gateway"], wait=True)

    def record(*steps):
        correlation_id = str(uuid.uuid4())
        for offset, (event_type, payload, *decided) in enumerate(steps):
            store.record(
                AuditRecord(
                    correlation_id=correlation_id,
                    event_type=event_type,
                    actor="sentinel-gateway",
                    decision=decided[0]
                    if decided
                    else "HUMAN_REVIEW"
                    if event_type is AuditEventType.DECISION_MADE
                    else None,
                    payload=payload,
                    created_at=START + timedelta(seconds=offset),
                )
            )
        return correlation_id

    yield record
    store.close()


@pytest.fixture
def reader(audit_database):
    reader = PostgresAuditReader.connect(audit_database["reader"])
    yield reader
    reader.close()


def held(trail, reason="Held."):
    return trail(
        (AuditEventType.ACTION_RECEIVED, {"note": "received"}),
        (AuditEventType.DECISION_MADE, {"note": "decided"}),
        (
            AuditEventType.EXPLANATION_GENERATED,
            {"evidence": {"plain_english_reason": reason}},
        ),
        (AuditEventType.APPROVAL_DECIDED, {"note": "settled"}),
        (
            AuditEventType.EXPLANATION_GENERATED,
            {"evidence": {"plain_english_reason": "Done."}},
        ),
    )


def test_events_come_newest_first_and_filter(trail, reader):
    first = held(trail)
    second = held(trail)
    events = reader.events()
    assert [e.position for e in events] == list(range(10, 0, -1))
    assert events[0].event_id == "EVT-000010"
    assert events[0].created_at.tzinfo is not None
    mine = reader.events(correlation_id=first)
    assert {e.correlation_id for e in mine} == {first}
    assert [e.position for e in mine] == [5, 4, 3, 2, 1]
    decisions = reader.events(event_type="decision_made")
    assert [(e.correlation_id, e.decision) for e in decisions] == [
        (second, "HUMAN_REVIEW"),
        (first, "HUMAN_REVIEW"),
    ]
    page = reader.events(before=4, limit=2)
    assert [e.position for e in page] == [3, 2]


def test_each_event_comes_with_its_link_in_the_hash_chain(trail, reader):
    held(trail)

    events = list(reversed(reader.events()))

    assert all(len(event.event_hash) == 64 for event in events)
    assert events[0].previous_event_hash == "0" * 64
    for earlier, later in pairwise(events):
        assert later.previous_event_hash == earlier.event_hash


def test_the_timeline_reads_an_action_through_audit_reader(trail, reader):
    correlation_id = held(trail)
    held(trail)

    timeline = build_timeline(
        correlation_id, reader.events(correlation_id=correlation_id, limit=MAX_STEPS)
    )

    assert timeline is not None
    assert [step.event_id for step in timeline.steps][:2] == [
        "EVT-000001",
        "EVT-000001",
    ]
    assert timeline.steps[-1].event_id == "EVT-000005"
    assert all(step.event_hash for step in timeline.steps)


def asked_and_decided(trail, tool, decision, risk=None):
    """An action asked for and decided, as the gateway records them."""
    return trail(
        (
            AuditEventType.ACTION_RECEIVED,
            {
                "authenticated_agent_id": "AGT-001",
                "session": {"customer_id": "CUS-000123"},
                "request": {"tool_name": tool, "customer_scope": "CUS-000123"},
            },
        ),
        (
            AuditEventType.DECISION_MADE,
            {
                "reason_codes": ["WITHIN_POLICY"],
                "summary": f"Decided {tool}.",
                "approval_id": "APR-000001" if decision == "HUMAN_REVIEW" else None,
                "risk": {"risk_score": risk[0], "risk_band": risk[1]} if risk else None,
                "checks": [],
            },
            decision,
        ),
    )


def test_decisions_come_with_what_was_asked_newest_first_and_filter(trail, reader):
    refund = asked_and_decided(trail, "issue_refund", "HUMAN_REVIEW", (0.41, "medium"))
    lookup = asked_and_decided(trail, "get_transactions", "ALLOW", (0.05, "low"))
    export = asked_and_decided(trail, "export_customers", "BLOCK")
    unread = trail((AuditEventType.DECISION_MADE, {"summary": 42}, "BLOCK"))

    found = reader.decisions()

    assert [row.correlation_id for row in found] == [unread, export, lookup, refund]
    held = found[3]
    assert (held.agent_id, held.tool_name, held.customer_id) == (
        "AGT-001",
        "issue_refund",
        "CUS-000123",
    )
    assert (held.decision, held.reason_codes, held.summary) == (
        "HUMAN_REVIEW",
        ["WITHIN_POLICY"],
        "Decided issue_refund.",
    )
    assert (held.risk_score, held.risk_band, held.approval_id) == (
        0.41,
        "medium",
        "APR-000001",
    )
    assert held.decided_at == START + timedelta(seconds=1)
    assert (found[1].risk_score, found[1].risk_band) == (None, None)
    assert (found[0].tool_name, found[0].agent_id, found[0].summary) == (
        None,
        None,
        None,
    )
    assert [r.correlation_id for r in reader.decisions(decision="ALLOW")] == [lookup]
    assert [r.correlation_id for r in reader.decisions(tool="issue_refund")] == [refund]
    assert [r.correlation_id for r in reader.decisions(risk_band="low")] == [lookup]
    assert [r.correlation_id for r in reader.decisions(before=found[1].position)] == [
        lookup,
        refund,
    ]
    assert [r.correlation_id for r in reader.decisions(limit=1)] == [unread]


def test_the_memory_reader_finds_the_same_decisions(trail, reader):
    asked_and_decided(trail, "issue_refund", "HUMAN_REVIEW", (0.41, "medium"))
    asked_and_decided(trail, "get_transactions", "ALLOW", (0.05, "low"))
    asked_and_decided(trail, "export_customers", "BLOCK")
    trail((AuditEventType.DECISION_MADE, {"risk": "not an object"}, "BLOCK"))
    memory = MemoryAuditReader(reader.events(limit=100))

    for filters in (
        {},
        {"decision": "BLOCK"},
        {"tool": "get_transactions"},
        {"risk_band": "medium"},
        {"before": 5},
        {"limit": 2},
    ):
        assert memory.decisions(**filters) == reader.decisions(**filters), filters


def test_each_agents_status_is_its_latest_quarantine_or_release(trail, reader):
    asked_and_decided(trail, "get_transactions", "ALLOW", (0.05, "low"))
    last = asked_and_decided(trail, "issue_refund", "BLOCK")
    trail(
        (
            AuditEventType.AGENT_QUARANTINED,
            {"agent_id": "AGT-001", "cause": "kill_switch", "reason": "Odd refunds"},
        ),
        (
            AuditEventType.AGENT_RELEASED,
            {"agent_id": "AGT-001", "reason": "Checked"},
        ),
    )
    trail(
        (
            AuditEventType.AGENT_QUARANTINED,
            {
                "agent_id": "AGT-002",
                "cause": "repeated_violations",
                "reason": "Three blocked actions",
            },
        )
    )

    vera, other = reader.agents()

    assert (vera.agent_id, vera.quarantined, vera.cause, vera.reason) == (
        "AGT-001",
        False,
        None,
        "Checked",
    )
    assert vera.changed_at == START + timedelta(seconds=1)
    assert vera.changed_by == "sentinel-gateway"
    assert vera.last_correlation_id == last
    assert vera.last_action_at == START
    assert (other.agent_id, other.quarantined, other.cause) == (
        "AGT-002",
        True,
        "repeated_violations",
    )
    assert (other.last_action_at, other.last_correlation_id) == (None, None)
    assert MemoryAuditReader(reader.events(limit=100)).agents() == [vera, other]


def test_explanations_come_oldest_first(trail, reader):
    correlation_id = held(trail, reason="Above the limit.")
    found = reader.explanations(correlation_id)
    assert [e["evidence"]["plain_english_reason"] for e in found] == [
        "Above the limit.",
        "Done.",
    ]
    assert reader.explanations(str(uuid.uuid4())) == []


def incident(trail, *, severity="critical", agent_id="AGT-001"):
    """Open an incident the way the gateway does; returns its correlation ID."""
    return trail(
        (
            AuditEventType.INCIDENT_OPENED,
            {
                "agent_id": agent_id,
                "kind": "quarantine",
                "severity": severity,
                "summary": "Vera (AGT-001) quarantined by USRASA001 with the kill switch",
                "correlation_ids": [str(uuid.uuid4())],
            },
        )
    )


def test_incidents_are_read_with_whether_they_are_closed(trail, reader):
    incident(trail)
    incident(trail, severity="high")
    trail(
        (
            AuditEventType.INCIDENT_CLOSED,
            {
                "incident_id": "INC-000001",
                "agent_id": "AGT-001",
                "reason": "Checked and safe",
            },
        )
    )
    incident(trail, agent_id="AGT-002")

    every = reader.incidents()
    assert [row.incident.incident_id for row in every] == [
        "INC-000004",
        "INC-000002",
        "INC-000001",
    ]
    first = reader.incident("INC-000001")
    assert first.incident.status == "closed"
    assert first.closed_reason == "Checked and safe"
    assert first.closed_by == "sentinel-gateway"
    assert first.incident.closed_at == START
    assert first.kind == "quarantine"
    still_open = reader.incidents(open_only=True, severity="critical")
    assert [row.incident.incident_id for row in still_open] == ["INC-000004"]
    assert reader.incident("INC-000003") is None
    assert reader.incident("INC-999999") is None


def test_the_reader_is_ready_with_an_empty_trail(reader):
    assert reader.ready()
    assert reader.events() == []


def test_a_wrong_password_makes_the_trail_unavailable(audit_database):
    url = make_conninfo(audit_database["reader"], password="not-the-password")
    reader = PostgresAuditReader.connect(url, timeout_seconds=1.0)
    try:
        assert not reader.ready()
        with pytest.raises(AuditUnavailable):
            reader.events()
        with pytest.raises(AuditUnavailable):
            reader.explanations(str(uuid.uuid4()))
        with pytest.raises(AuditUnavailable):
            reader.incidents()
    finally:
        reader.close()


def test_the_dashboard_shows_the_trail_it_reads(
    audit_database, trail, make_app, open_browser
):
    correlation_id = held(trail)
    settings = Settings(
        session_key="k" * 32,
        secure_cookies=False,
        audit_database_url=audit_database["reader_url"],
    )
    browser = open_browser(make_app(settings, audit=None))
    with browser.client:
        browser.sign_in(ADMIN)
        viewer = browser.get(f"/admin/audit?correlation_id={correlation_id}")
        assert viewer.status_code == 200
        assert "5 events of" in viewer.text
        assert browser.get("/readyz").json()["audit"] == "ready"


def test_an_incident_that_cannot_be_read_is_left_out(caplog):
    good = {
        "agent_id": "AGT-001",
        "kind": "quarantine",
        "severity": "critical",
        "summary": "Vera quarantined",
        "correlation_ids": [str(uuid.uuid4())],
    }
    rows = [
        AuditRow(
            position=position,
            event_id=f"EVT-{position:06d}",
            correlation_id=str(uuid.uuid4()),
            event_type="incident_opened",
            actor="sentinel-gateway",
            decision=None,
            policy_version=None,
            model_version=None,
            payload=payload,
            created_at=START,
        )
        for position, payload in (
            (1, good),
            (2, {"severity": "critical"}),
            (3, {**good, "trace_id": "0af7651916cd43dd8448eb211c80319c"}),
        )
    ]

    found = MemoryAuditReader(rows).incidents()

    assert {row.incident.incident_id for row in found} == {"INC-000001", "INC-000003"}
    assert "incident at position 2 could not be read" in caplog.text
