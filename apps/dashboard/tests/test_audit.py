"""Reading the audit trail from PostgreSQL as audit_reader (needs AUDIT_TEST_DATABASE_URL)."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from psycopg.conninfo import make_conninfo

from approval_service.staff import SEED_STAFF
from dashboard.audit import AuditUnavailable, PostgresAuditReader
from dashboard.config import Settings
from sentinel_audit.store import AuditStore
from sentinel_contracts import AuditEventType, AuditRecord

ADMIN = SEED_STAFF[3].staff_id
START = datetime(2027, 1, 15, 9, 0, tzinfo=UTC)


@pytest.fixture
def trail(audit_database):
    """Records events as the gateway does; returns the new events' correlation IDs."""
    store = AuditStore.connect(audit_database["gateway"], wait=True)

    def record(*steps):
        correlation_id = str(uuid.uuid4())
        for offset, (event_type, payload) in enumerate(steps):
            store.record(
                AuditRecord(
                    correlation_id=correlation_id,
                    event_type=event_type,
                    actor="sentinel-gateway",
                    decision="HUMAN_REVIEW"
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


def test_explanations_come_oldest_first(trail, reader):
    correlation_id = held(trail, reason="Above the limit.")
    found = reader.explanations(correlation_id)
    assert [e["evidence"]["plain_english_reason"] for e in found] == [
        "Above the limit.",
        "Done.",
    ]
    assert reader.explanations(str(uuid.uuid4())) == []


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
