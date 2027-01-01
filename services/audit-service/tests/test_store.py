"""The PostgreSQL audit store, its privileges and the tamper test (US-19.1 to US-19.4).

These tests need AUDIT_TEST_DATABASE_URL and are skipped without it.
"""

import json
import math
import random
import struct
import threading
import uuid
from datetime import UTC, datetime, timedelta
from itertools import pairwise

import psycopg
import pytest
from psycopg import errors, sql
from psycopg.conninfo import make_conninfo

from sentinel_audit.cli import main
from sentinel_audit.events import GENESIS_HASH
from sentinel_audit.migrate import (
    GATEWAY_ROLE,
    READER_ROLE,
    migrate,
    pending_migrations,
)
from sentinel_audit.store import AuditStore
from sentinel_audit.verify import verify_chain
from sentinel_contracts import AuditEventType, Decision

GATEWAY_PASSWORD = "gateway-password-for-tests-only"
READER_PASSWORD = "reader-password-for-tests-only"


def request_payload(correlation_id, **changes):
    request = {
        "correlation_id": correlation_id,
        "session_id": "SES-00000042",
        "agent_id": "AGT-001",
        "customer_scope": "CUS-000123",
        "task_type": "account_inquiry",
        "tool_name": "get_transactions",
        "arguments": {"customer_id": "CUS-000123", "limit": 5},
        "provenance_labels": {"customer_id": "system"},
        "requested_at": "2027-01-15T08:00:00Z",
    }
    return {"authenticated_agent_id": "AGT-001", "request": {**request, **changes}}


class TestMigrations:
    def test_migrate_creates_the_schema_once(self, database):
        assert migrate(database.admin_url, database.password) == [
            "001_audit_trail",
            "002_history_indexes",
            "003_audit_reader",
            "004_containment_and_incidents",
            "005_gateway_decisions",
        ]
        assert migrate(database.admin_url, database.password) == []

    def test_the_history_reads_have_indexes(self, migrated):
        with migrated.admin() as conn:
            names = {
                row[0]
                for row in conn.execute(
                    "SELECT indexname FROM pg_indexes WHERE schemaname = 'audit'"
                )
            }

        assert {
            "tool_calls_by_session",
            "tool_calls_by_customer",
            "events_by_type_and_time",
            "events_by_agent_containment",
        } <= names

    def test_an_agents_latest_quarantine_or_release_is_read_from_the_index(
        self, migrated
    ):
        with migrated.admin() as conn:
            conn.execute("SET enable_seqscan = off")
            plan = "\n".join(
                row[0]
                for row in conn.execute(
                    "EXPLAIN SELECT position FROM audit.events"
                    " WHERE event_type IN ('agent_quarantined', 'agent_released')"
                    " AND payload->>'agent_id' = 'AGT-001'"
                    " ORDER BY position DESC LIMIT 1"
                )
            )

        assert "events_by_agent_containment" in plan

    def test_a_hosted_databases_own_administrator_can_migrate_again(
        self, hosted_database
    ):
        """Render's default user can create roles but is not a superuser, and the
        setup runs again on every deployment (ADR-027)."""
        admin_url = hosted_database(roles=(GATEWAY_ROLE, READER_ROLE))
        versions = [version for version, _ in pending_migrations()]

        assert migrate(admin_url, GATEWAY_PASSWORD, READER_PASSWORD) == versions
        assert migrate(admin_url, GATEWAY_PASSWORD, READER_PASSWORD) == []

        with psycopg.connect(admin_url) as conn:
            rights = conn.execute(
                "SELECT rolname, rolsuper, rolcreatedb, rolcreaterole, rolcanlogin"
                " FROM pg_roles WHERE rolname = ANY(%s) ORDER BY rolname",
                ([GATEWAY_ROLE, READER_ROLE],),
            ).fetchall()
        assert rights == [
            (READER_ROLE, False, False, False, True),
            (GATEWAY_ROLE, False, False, False, True),
        ]
        for role, password in (
            (GATEWAY_ROLE, GATEWAY_PASSWORD),
            (READER_ROLE, READER_PASSWORD),
        ):
            url = make_conninfo(admin_url, user=role, password=password)
            with psycopg.connect(url) as conn:
                assert conn.execute("SELECT current_user").fetchone()[0] == role

    def test_a_role_with_a_right_it_must_not_have_stops_the_migration(self, database):
        migrate(database.admin_url, database.password)
        granted = sql.SQL("ALTER ROLE {} CREATEDB").format(sql.Identifier(GATEWAY_ROLE))
        removed = sql.SQL("ALTER ROLE {} NOCREATEDB").format(
            sql.Identifier(GATEWAY_ROLE)
        )
        with database.admin() as conn:
            conn.execute(granted)
        try:
            with pytest.raises(ValueError, match="sentinel_gateway has CREATEDB"):
                migrate(database.admin_url, database.password)
        finally:
            with database.admin() as conn:
                conn.execute(removed)

    def test_migrate_refuses_a_short_gateway_password(self, database):
        with pytest.raises(ValueError, match="at least 16"):
            migrate(database.admin_url, "short")
        with pytest.raises(ValueError, match="reader's database password"):
            migrate(database.admin_url, database.password, "short")

    def test_the_reader_can_sign_in_only_once_it_has_a_password(
        self, database, store, record
    ):
        reader_url = make_conninfo(
            database.admin_url, user=READER_ROLE, password=READER_PASSWORD
        )
        with pytest.raises(psycopg.OperationalError):
            psycopg.connect(reader_url).close()

        migrate(database.admin_url, database.password, READER_PASSWORD)
        store.record(record())

        with psycopg.connect(reader_url, autocommit=True) as conn:
            assert conn.execute("SELECT count(*) FROM audit.events").fetchone()[0] == 1
            for statement in (
                "SELECT * FROM audit.tool_calls",
                "INSERT INTO audit.events SELECT * FROM audit.events",
                "UPDATE audit.events SET actor = 'someone-else'",
                "DELETE FROM audit.events",
                "SELECT * FROM audit.schema_migrations",
                "SELECT * FROM gateway.decisions",
            ):
                with pytest.raises(errors.InsufficientPrivilege):
                    conn.execute(statement)

        migrate(database.admin_url, database.password)
        with pytest.raises(psycopg.OperationalError):
            psycopg.connect(reader_url).close()

    def test_the_migrate_command_reads_its_settings_from_the_environment(
        self, database, monkeypatch, capsys
    ):
        monkeypatch.setenv("AUDIT_ADMIN_DATABASE_URL", database.admin_url)
        monkeypatch.setenv("AUDIT_GATEWAY_DB_PASSWORD", database.password)

        assert main(["migrate"]) == 0
        assert main(["migrate"]) == 0
        out = capsys.readouterr().out
        assert (
            "Applied 5 migration(s): 001_audit_trail, 002_history_indexes, "
            "003_audit_reader, 004_containment_and_incidents, 005_gateway_decisions"
            in out
        )
        assert "already up to date" in out


class TestAppending:
    def test_events_form_a_chain_that_verifies(self, store, trail):
        for event in trail("ALLOW") + trail("BLOCK"):
            store.record(event)

        events = list(store.events())

        assert [e.event_id for e in events] == [f"EVT-00000{n}" for n in range(1, 7)]
        assert events[0].previous_event_hash == GENESIS_HASH
        assert all(b.previous_event_hash == a.event_hash for a, b in pairwise(events))
        assert verify_chain(events).intact

    def test_an_event_reads_back_exactly_as_it_was_hashed(self, store, record):
        written = store.record(
            record(
                payload={
                    "reason_codes": ["UNKNOWN_TOOL"],
                    "note": "café, naïve, 東京",
                    "score": 0.30000000000000004,
                    "nested": {"b": [1, 2.5, None, True], "a": {}},
                },
                policy_version="1.2.0",
                model_version="0.3.1",
            )
        )

        [read] = list(store.events())

        assert read == written
        assert read.computed_hash() == read.event_hash

    def test_numbers_are_hashed_as_postgresql_gives_them_back(self, store, record):
        """jsonb keeps what a number is worth, not how it was written. An agent chooses
        the numbers in its request, so one must not make the chain look broken (US-29)."""
        chosen = [
            1e16,
            -0.0,
            1.0,
            1e-7,
            1.5e300,
            5e-324,
            1.7976931348623157e308,
            10**30,
        ]
        source = random.Random(29)
        bits = (source.getrandbits(64).to_bytes(8, "big") for _ in range(2_000))
        doubles = [number for (number,) in map(struct.Struct("d").unpack, bits)]
        numbers = [*chosen, *filter(math.isfinite, doubles)]

        written = store.record(record(payload={"numbers": numbers, "n": {"a": [1e16]}}))

        [read] = list(store.events())
        assert read == written
        # As doubles: a large one comes back as the whole number its digits spell.
        assert [*map(float, read.payload["numbers"])] == [*map(float, numbers)]
        assert verify_chain([read]).intact

    def test_a_well_formed_request_is_stored_as_a_tool_call(
        self, migrated, store, record
    ):
        cid = str(uuid.uuid4())
        received = record(
            correlation_id=cid,
            event_type=AuditEventType.ACTION_RECEIVED,
            decision=None,
            payload=request_payload(cid),
        )
        store.record(received)
        store.record(received)
        store.record(
            record(
                event_type=AuditEventType.ACTION_RECEIVED,
                decision=None,
                payload={"request": {"tool_name": "Export-All"}},
            )
        )

        with migrated.admin() as conn:
            rows = conn.execute(
                "SELECT correlation_id, tool_name, arguments FROM audit.tool_calls"
            ).fetchall()
        assert rows == [
            (cid, "get_transactions", {"customer_id": "CUS-000123", "limit": 5})
        ]

    def test_events_for_one_action_can_be_read_alone(self, store, trail):
        first, second = trail(), trail()
        for event in first + second:
            store.record(event)

        events = list(store.events(correlation_id=second[0].correlation_id))

        assert [e.event_type for e in events] == [
            "action_received",
            "decision_made",
            "action_executed",
        ]

    @pytest.mark.parametrize(
        ("event_type", "payload"),
        [
            (AuditEventType.AGENT_QUARANTINED, {"agent_id": "AGT-001"}),
            (AuditEventType.AGENT_RELEASED, {"agent_id": "AGT-001"}),
            (
                AuditEventType.INCIDENT_OPENED,
                {
                    "agent_id": "AGT-001",
                    "kind": "other_customer",
                    "severity": "high",
                    "summary": "get_transactions blocked",
                    "correlation_ids": ["7a1c9e42-0b3d-4f6a-8e2c-5d7f9b1a3c5e"],
                },
            ),
            (
                AuditEventType.INCIDENT_CLOSED,
                {
                    "incident_id": "INC-000001",
                    "agent_id": "AGT-001",
                    "reason": "Released after review",
                },
            ),
        ],
    )
    def test_containment_and_incident_events_are_accepted(
        self, store, record, event_type, payload
    ):
        written = store.record(
            record(event_type=event_type, decision=None, payload=payload)
        )

        [read] = list(store.events())
        assert read == written
        assert read.event_type == event_type.value
        assert verify_chain([read]).intact

    def test_an_unknown_event_type_is_refused(self, migrated):
        with migrated.admin() as conn, pytest.raises(errors.CheckViolation):
            conn.execute(
                "INSERT INTO audit.events (position, event_id, correlation_id,"
                " event_type, actor, payload, created_at, previous_event_hash,"
                " event_hash) VALUES (1, 'EVT-000001', %s, 'incident_reopened',"
                " 'sentinel-gateway', '{}', now(), %s, %s)",
                (str(uuid.uuid4()), GENESIS_HASH, "a" * 64),
            )

    def test_concurrent_writers_keep_one_unbroken_chain(self, store, record):
        def write():
            for _ in range(10):
                store.record(record())

        threads = [threading.Thread(target=write) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)

        report = verify_chain(store.events())
        assert report.intact
        assert report.checked == 80

    def test_readiness_follows_the_database(self, store):
        assert store.ready()
        broken = AuditStore.connect(
            "postgresql://nobody:wrong@127.0.0.1:1/none", timeout_seconds=0.5
        )
        try:
            assert not broken.ready()
        finally:
            broken.close()


NOW = datetime(2027, 1, 15, 8, 0, tzinfo=UTC)
SESSION = {
    "session_id": "SES-00000042",
    "customer_id": "CUS-000123",
    "agent_id": "AGT-001",
    "task_type": "account_inquiry",
}


class TestHistory:
    """What the gateway reads back for the risk engine and the velocity limits."""

    @pytest.fixture
    def act(self, store, record):
        """Write one action the way the gateway does and return its correlation ID."""

        def write(
            *, at=NOW, decisions=("ALLOW",), session=SESSION, agent="AGT-001", **request
        ):
            cid = str(uuid.uuid4())
            fields = {
                "session_id": session["session_id"],
                "customer_scope": session["customer_id"],
                "agent_id": agent,
                "requested_at": at.isoformat(),
                **request,
            }
            payload = {
                **request_payload(cid, **fields),
                "authenticated_agent_id": agent,
                "session": session,
            }
            store.record(
                record(
                    correlation_id=cid,
                    event_type=AuditEventType.ACTION_RECEIVED,
                    decision=None,
                    payload=payload,
                    created_at=at,
                )
            )
            for decision in decisions:
                store.record(
                    record(
                        correlation_id=cid,
                        decision=decision,
                        payload={"reason_codes": ["WITHIN_POLICY"]},
                        created_at=at,
                    )
                )
            return cid

        return write

    def recent(self, store, **changes):
        query = {
            "session_id": "SES-00000042",
            "customer_scope": "CUS-000123",
            "since": NOW - timedelta(hours=24),
            "until": NOW,
            "exclude": str(uuid.uuid4()),
            "limit": 500,
            **changes,
        }
        return store.recent_tool_calls(**query)

    def test_it_reads_the_session_and_the_customer_newest_first(self, store, act):
        other_session = {**SESSION, "session_id": "SES-00000043"}
        stranger = {
            **SESSION,
            "session_id": "SES-00000044",
            "customer_id": "CUS-000456",
        }
        oldest = act(at=NOW - timedelta(hours=3), session=other_session)
        newest = act(at=NOW - timedelta(seconds=5))
        act(at=NOW - timedelta(seconds=1), session=stranger)

        rows = self.recent(store)

        assert [row["correlation_id"] for row in rows] == [newest, oldest]
        assert rows[0]["session"] == SESSION
        assert rows[0]["authenticated_agent_id"] == "AGT-001"
        assert rows[0]["decision"] == "ALLOW"
        assert rows[0]["arguments"] == {"customer_id": "CUS-000123", "limit": 5}
        assert rows[0]["requested_at"] == NOW - timedelta(seconds=5)

    def test_it_keeps_to_the_window_the_limit_and_decided_actions(self, store, act):
        act(at=NOW - timedelta(hours=24, seconds=1))
        on_the_edge = act(at=NOW - timedelta(hours=24))
        undecided = act(at=NOW - timedelta(seconds=30), decisions=())
        current = act(at=NOW)
        later = act(at=NOW + timedelta(seconds=1))

        everything = self.recent(store, exclude=current)
        newest = self.recent(store, exclude=current, limit=1)

        found = [row["correlation_id"] for row in everything]
        assert found == [on_the_edge]
        assert undecided not in found and later not in found
        assert newest == everything[:1]

    def test_it_gives_the_first_decision_on_each_action(self, store, act):
        act(decisions=("HUMAN_REVIEW", "ALLOW"), at=NOW - timedelta(seconds=10))

        (row,) = self.recent(store)

        assert row["decision"] == "HUMAN_REVIEW"

    def test_it_counts_what_an_agent_sent_in_the_last_minute_by_tool(
        self, store, record, act
    ):
        act(at=NOW - timedelta(seconds=61))
        act(at=NOW - timedelta(seconds=60))
        act(at=NOW - timedelta(seconds=30), tool_name="get_customer")
        act(at=NOW, agent="AGT-002")
        store.record(
            record(
                event_type=AuditEventType.ACTION_RECEIVED,
                decision=None,
                payload={"authenticated_agent_id": "AGT-001", "request": {}},
                created_at=NOW,
            )
        )

        counts = store.agent_actions(
            agent_id="AGT-001", since=NOW - timedelta(minutes=1)
        )

        assert counts == {"get_transactions": 1, "get_customer": 1, "": 1}
        assert store.agent_actions(agent_id="AGT-009", since=NOW) == {}


class TestContainment:
    """What the gateway reads back to know whether an agent is quarantined and how
    often its actions were blocked (US-05, ADR-024)."""

    @pytest.fixture
    def contain(self, store, record):
        def write(event_type, agent_id="AGT-001"):
            return store.record(
                record(
                    event_type=event_type,
                    decision=None,
                    payload={"agent_id": agent_id, "reason": "Recorded in a test"},
                )
            )

        return write

    @pytest.fixture
    def decide(self, store, record):
        """Write one action's action_received and decision_made, and return the
        stored decision_made event."""

        def write(*, agent="AGT-001", decision=Decision.BLOCK, at=NOW, checks=None):
            cid = str(uuid.uuid4())
            store.record(
                record(
                    correlation_id=cid,
                    event_type=AuditEventType.ACTION_RECEIVED,
                    decision=None,
                    payload={
                        **request_payload(cid, agent_id=agent),
                        "authenticated_agent_id": agent,
                    },
                    created_at=at,
                )
            )
            return store.record(
                record(
                    correlation_id=cid,
                    decision=decision,
                    payload={
                        "reason_codes": ["OUTSIDE_CUSTOMER_SCOPE"],
                        "checks": checks or [{"check": "customer_scope"}],
                    },
                    created_at=at,
                )
            )

        return write

    def test_an_agent_never_contained_has_no_containment_event(self, store, contain):
        contain(AuditEventType.AGENT_QUARANTINED, agent_id="AGT-002")

        assert store.latest_containment("AGT-001") is None

    def test_the_latest_quarantine_or_release_is_found(self, store, contain):
        contain(AuditEventType.AGENT_QUARANTINED)
        released = contain(AuditEventType.AGENT_RELEASED)
        contain(AuditEventType.INCIDENT_CLOSED)

        assert store.latest_containment("AGT-001") == {
            "position": released.position,
            "event_type": "agent_released",
            "created_at": released.created_at,
        }

    def test_blocked_decisions_come_oldest_first_with_their_checks(self, store, decide):
        checks = [{"check": "bank_policy", "decision": "BLOCK"}]
        first = decide(at=NOW - timedelta(minutes=10), checks=checks)
        second = decide(decision=Decision.QUARANTINE)

        rows = store.blocked_decisions(
            agent_id="AGT-001", since=NOW - timedelta(minutes=10), after=0
        )

        assert rows == [
            {
                "position": first.position,
                "correlation_id": first.correlation_id,
                "checks": checks,
            },
            {
                "position": second.position,
                "correlation_id": second.correlation_id,
                "checks": [{"check": "customer_scope"}],
            },
        ]

    def test_only_the_agent_s_blocks_in_the_window_after_the_position_are_read(
        self, store, decide
    ):
        decide(at=NOW - timedelta(minutes=10, seconds=1))
        before = decide()
        decide(agent="AGT-002")
        decide(decision=Decision.ALLOW)
        decide(decision=Decision.HUMAN_REVIEW)
        after = decide()

        rows = store.blocked_decisions(
            agent_id="AGT-001",
            since=NOW - timedelta(minutes=10),
            after=before.position,
        )

        assert [row["correlation_id"] for row in rows] == [after.correlation_id]


class TestOpenIncidents:
    @pytest.fixture
    def write(self, store, record):
        def event(event_type, **payload):
            return store.record(
                record(event_type=event_type, decision=None, payload=payload)
            )

        return event

    def test_an_agent_s_incidents_of_a_kind_that_nobody_closed(self, store, write):
        first = write(
            AuditEventType.INCIDENT_OPENED, agent_id="AGT-001", kind="quarantine"
        )
        second = write(
            AuditEventType.INCIDENT_OPENED, agent_id="AGT-001", kind="quarantine"
        )
        write(AuditEventType.INCIDENT_OPENED, agent_id="AGT-001", kind="bulk_export")
        write(AuditEventType.INCIDENT_OPENED, agent_id="AGT-002", kind="quarantine")
        write(
            AuditEventType.INCIDENT_CLOSED,
            agent_id="AGT-001",
            incident_id=f"INC-{first.position:06d}",
            reason="Released after review",
        )

        assert store.open_incidents(agent_id="AGT-001", kind="quarantine") == [
            second.position
        ]
        assert store.open_incidents(agent_id="AGT-003", kind="quarantine") == []


class TestPrivileges:
    @pytest.mark.parametrize(
        "statement",
        [
            "UPDATE audit.events SET actor = 'someone-else'",
            "DELETE FROM audit.events",
            "TRUNCATE audit.events",
            "UPDATE audit.tool_calls SET tool_name = 'export_customers'",
            "DELETE FROM audit.tool_calls",
            "DROP TABLE audit.events",
            "ALTER TABLE audit.events DISABLE TRIGGER events_append_only",
            "SELECT * FROM audit.schema_migrations",
            "CREATE TABLE audit.shadow (id int)",
        ],
    )
    def test_the_gateway_role_can_only_add_and_read(
        self, migrated, store, record, statement
    ):
        store.record(record())

        with migrated.gateway() as conn, pytest.raises(errors.InsufficientPrivilege):
            conn.execute(statement)

    @pytest.mark.parametrize(
        "statement",
        [
            "UPDATE audit.events SET actor = 'someone-else'",
            "DELETE FROM audit.events",
            "TRUNCATE audit.events",
        ],
    )
    def test_even_the_owner_cannot_change_audit_rows(
        self, migrated, store, record, statement
    ):
        store.record(record())

        with (
            migrated.admin() as conn,
            pytest.raises(psycopg.Error, match="append-only"),
        ):
            conn.execute(statement)


CLAIMED_AT = datetime(2027, 1, 15, 8, 0, tzinfo=UTC)
FINGERPRINT = "a" * 64
STORED_OUTCOME = {"decision": {"decision": "BLOCK"}, "execution": None}


class TestDecisionRecord:
    """The gateway's record of decisions by correlation ID, beside the trail
    (US-23b.1, ADR-028)."""

    def claim(self, store, correlation_id, *, fingerprint=FINGERPRINT, at=CLAIMED_AT):
        mine = str(uuid.uuid4())
        row = store.claim_decision(
            correlation_id=correlation_id,
            fingerprint=fingerprint,
            claim=mine,
            at=at,
            expired_before=at - timedelta(hours=1),
        )
        return mine, row

    def test_the_first_request_claims_its_correlation_id(self, store):
        cid = str(uuid.uuid4())

        mine, row = self.claim(store, cid)

        assert row == {
            "fingerprint": FINGERPRINT,
            "claim": mine,
            "outcome": None,
            "created_at": CLAIMED_AT,
        }
        assert store.decision(cid) == row
        assert store.decision(str(uuid.uuid4())) is None

    def test_a_later_request_finds_the_claim_that_came_first(self, store):
        cid = str(uuid.uuid4())
        first, _ = self.claim(store, cid)

        second, row = self.claim(store, cid, fingerprint="b" * 64)

        assert second != first
        assert row["claim"] == first
        assert row["fingerprint"] == FINGERPRINT

    def test_only_the_claim_that_holds_the_id_keeps_its_outcome_once(self, store):
        cid = str(uuid.uuid4())
        mine, _ = self.claim(store, cid)
        keep = {"correlation_id": cid, "outcome": STORED_OUTCOME, "at": CLAIMED_AT}

        assert store.keep_decision(claim=str(uuid.uuid4()), **keep) is False
        assert store.keep_decision(claim=mine, **keep) is True
        assert store.keep_decision(claim=mine, **{**keep, "outcome": {}}) is False
        assert store.decision(cid)["outcome"] == STORED_OUTCOME

    def test_a_claim_given_up_frees_the_id_but_a_decided_one_stays(self, store):
        cid = str(uuid.uuid4())
        mine, _ = self.claim(store, cid)

        store.release_decision(correlation_id=cid, claim=str(uuid.uuid4()))
        assert store.decision(cid)["claim"] == mine
        store.release_decision(correlation_id=cid, claim=mine)
        assert store.decision(cid) is None

        again, row = self.claim(store, cid)
        assert row["claim"] == again
        store.keep_decision(
            correlation_id=cid, claim=again, outcome=STORED_OUTCOME, at=CLAIMED_AT
        )
        store.release_decision(correlation_id=cid, claim=again)
        assert store.decision(cid)["outcome"] == STORED_OUTCOME

    def test_a_claim_an_hour_old_no_longer_holds_its_id_and_is_removed(self, store):
        old, other = str(uuid.uuid4()), str(uuid.uuid4())
        self.claim(store, old)
        self.claim(store, other)
        later = CLAIMED_AT + timedelta(hours=1, seconds=1)

        mine, row = self.claim(store, old, fingerprint="b" * 64, at=later)

        assert row["claim"] == mine
        assert row["fingerprint"] == "b" * 64
        assert store.decision(other) is None

    def test_requests_that_arrive_together_leave_one_claim(self, store):
        cid = str(uuid.uuid4())
        results = []
        start = threading.Barrier(8)

        def claim():
            start.wait()
            results.append(self.claim(store, cid))

        threads = [threading.Thread(target=claim) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        holders = {row["claim"] for _, row in results}
        assert len(holders) == 1
        assert [mine for mine, row in results if row["claim"] == mine] == [
            holders.pop()
        ]

    def test_the_record_is_ready_once_migrated(self, store):
        assert store.decisions_ready() is True

    @pytest.mark.parametrize(
        "statement",
        [
            "TRUNCATE gateway.decisions",
            "DROP TABLE gateway.decisions",
            "CREATE TABLE gateway.shadow (id int)",
            "ALTER TABLE gateway.decisions DROP CONSTRAINT decisions_pkey",
        ],
    )
    def test_the_gateway_role_can_only_use_the_rows(self, migrated, statement):
        with migrated.gateway() as conn, pytest.raises(errors.InsufficientPrivilege):
            conn.execute(statement)


class TestTampering:
    def tamper(self, database, statement):
        """Change rows the way a privileged attacker would: switch the guard off first."""
        with database.admin() as conn, conn.transaction():
            conn.execute("ALTER TABLE audit.events DISABLE TRIGGER events_append_only")
            conn.execute(statement)
            conn.execute("ALTER TABLE audit.events ENABLE TRIGGER events_append_only")

    def test_verify_chain_passes_on_an_untouched_chain(
        self, migrated, store, trail, capsys
    ):
        for event in trail():
            store.record(event)

        assert main(["verify-chain", "--database-url", migrated.gateway_url]) == 0
        assert "Checked 3 events: the chain is intact." in capsys.readouterr().out

    def test_verify_chain_reports_an_event_edited_in_the_database(
        self, migrated, store, trail, capsys
    ):
        for event in trail("BLOCK"):
            store.record(event)
        self.tamper(
            migrated,
            "UPDATE audit.events SET decision = 'ALLOW',"
            ' payload = \'{"reason_codes": ["WITHIN_POLICY"]}\''
            " WHERE event_id = 'EVT-000002'",
        )

        code = main(["verify-chain", "--database-url", migrated.gateway_url])

        out = capsys.readouterr().out
        assert code == 1
        assert "the chain is broken" in out
        assert "EVT-000002: event_hash does not match its content" in out

    def test_verify_chain_reports_a_deleted_event(self, migrated, store, trail, capsys):
        for event in trail():
            store.record(event)
        self.tamper(migrated, "DELETE FROM audit.events WHERE event_id = 'EVT-000002'")

        assert main(["verify-chain", "--database-url", migrated.gateway_url]) == 1
        assert "EVT-000003: expected EVT-000002" in capsys.readouterr().out

    @pytest.fixture
    def refund(self, store, record):
        """One well-formed refund in the trail, so it has a row in tool_calls."""
        cid = str(uuid.uuid4())
        payload = request_payload(
            cid,
            tool_name="issue_refund",
            # Values that PostgreSQL's JSON could give back in another form.
            arguments={"amount": "120.00", "note": "café", "rate": 1.0, "n": 1e16},
            provenance_labels={"amount": "trusted_user_input"},
            requested_at="2027-01-15T02:00:00.123456-06:00",
        )
        store.record(
            record(
                correlation_id=cid,
                event_type=AuditEventType.ACTION_RECEIVED,
                decision=None,
                payload=payload,
            )
        )
        return cid

    @pytest.mark.parametrize(
        ("statement", "problem"),
        [
            (
                'UPDATE audit.tool_calls SET arguments = \'{"amount": "1.00"}\'',
                "arguments changed after it was written; EVT-000001 has the original",
            ),
            (
                "UPDATE audit.tool_calls SET agent_id = 'AGT-002', requested_at = now()",
                "agent_id, requested_at changed after it was written",
            ),
            ("DELETE FROM audit.tool_calls", "the row is missing; EVT-000001 has its"),
        ],
    )
    def test_verify_chain_reports_a_changed_tool_call(
        self, migrated, refund, statement, problem, capsys
    ):
        """The risk check reads the customer's earlier actions from tool_calls, which
        is not in the chain (US-29)."""
        command = ["verify-chain", "--database-url", migrated.gateway_url]
        assert main(command) == 0
        assert "Checked 1 tool calls: they match" in capsys.readouterr().out
        with migrated.admin() as conn, conn.transaction():
            conn.execute("ALTER TABLE audit.tool_calls DISABLE TRIGGER USER")
            conn.execute(statement)
            conn.execute("ALTER TABLE audit.tool_calls ENABLE TRIGGER USER")

        assert main(command) == 1
        out = capsys.readouterr().out
        assert "Checked 1 events: the chain is intact." in out
        assert f"tool_calls {refund}: {problem}" in out
        assert "Latest hash" not in out

    def test_verify_chain_reports_an_added_tool_call(self, migrated, refund, capsys):
        added = str(uuid.uuid4())
        with migrated.admin() as conn:
            conn.execute(
                "INSERT INTO audit.tool_calls SELECT %s, session_id, agent_id,"
                " customer_scope, task_type, tool_name, arguments, provenance_labels,"
                " requested_at, recorded_at FROM audit.tool_calls",
                (added,),
            )

        assert main(["verify-chain", "--database-url", migrated.gateway_url]) == 1
        problem = f"tool_calls {added}: no event holds the request of this row"
        assert problem in capsys.readouterr().out

    def test_a_malformed_first_request_does_not_look_like_tampering(
        self, migrated, store, record, capsys
    ):
        cid = str(uuid.uuid4())
        for payload in (
            {"request": {"tool_name": "Export-All"}},
            {"request": None},
            request_payload(cid),
            request_payload(cid, tool_name="get_customer"),
        ):
            store.record(
                record(
                    correlation_id=cid,
                    event_type=AuditEventType.ACTION_RECEIVED,
                    decision=None,
                    payload=payload,
                )
            )

        assert main(["verify-chain", "--database-url", migrated.gateway_url]) == 0
        assert "Checked 1 tool calls: they match" in capsys.readouterr().out

    def test_a_kept_hash_shows_that_the_last_event_was_removed(
        self, migrated, store, trail, capsys
    ):
        for event in trail():
            store.record(event)
        command = ["verify-chain", "--database-url", migrated.gateway_url]
        assert main(command) == 0
        kept = capsys.readouterr().out.splitlines()[-1].removeprefix("Latest hash: ")
        for event in trail():
            store.record(event)
        assert main([*command, "--kept-hash", kept.upper()]) == 0
        self.tamper(migrated, "DELETE FROM audit.events WHERE position >= 3")

        assert main(command) == 0
        assert main([*command, "--kept-hash", kept]) == 1
        assert "no longer holds the hash kept" in capsys.readouterr().out

    def test_a_kept_hash_must_look_like_one(self, capsys):
        with pytest.raises(SystemExit):
            main(["verify-chain", "--database-url", "x", "--kept-hash", "abc"])
        assert "a hash has 64 characters" in capsys.readouterr().err


class TestCompletenessCommand:
    def test_complete_trails_pass(self, migrated, store, trail, capsys):
        for event in trail("ALLOW") + trail("BLOCK"):
            store.record(event)

        assert main(["completeness", "--database-url", migrated.gateway_url]) == 0
        assert (
            "2 actions, 2 with a complete audit trail (100.0%)"
            in capsys.readouterr().out
        )

    def test_a_missing_final_event_fails(self, migrated, store, trail, capsys):
        events = trail("ALLOW")
        for event in events[:2]:
            store.record(event)
        missing = "9b0c4c55-0c9d-4a64-9e5d-4f2d4d8a7a11"

        code = main(
            [
                "completeness",
                "--database-url",
                migrated.gateway_url,
                "--correlation-id",
                missing,
            ]
        )

        out = capsys.readouterr().out
        assert code == 1
        assert "2 actions, 0 with a complete audit trail (0.0%)" in out
        assert f"{events[0].correlation_id}: expected one action_executed" in out
        assert f"{missing}: no audit events at all" in out


class TestTimelineCommand:
    """One action's timeline, with the whole chain checked (US-06b.2, ADR-025)."""

    def test_it_prints_the_timeline_and_confirms_the_chain(
        self, migrated, store, trail, capsys
    ):
        mine = trail("BLOCK")
        for event in trail("ALLOW") + mine:
            store.record(event)
        correlation_id = mine[0].correlation_id

        code = main(
            ["timeline", correlation_id.upper(), "--database-url", migrated.gateway_url]
        )

        captured = capsys.readouterr()
        assert code == 0
        timeline = json.loads(captured.out)
        assert timeline["correlation_id"] == correlation_id
        assert timeline["outcome"] == "stopped"
        assert [step["event_id"] for step in timeline["steps"]] == [
            "EVT-000004",
            "EVT-000004",
            "EVT-000004",
            "EVT-000005",
            "EVT-000005",
            "EVT-000006",
        ]
        assert all(len(step["event_hash"]) == 64 for step in timeline["steps"])
        assert (
            "Checked 6 events, the timeline's 3 among them: the chain is intact."
            in captured.err
        )

    def test_a_broken_chain_fails_even_outside_the_action(
        self, migrated, store, trail, capsys
    ):
        other, mine = trail("ALLOW"), trail("BLOCK")
        for event in other + mine:
            store.record(event)
        TestTampering().tamper(
            migrated,
            "UPDATE audit.events SET actor = 'someone-else'"
            " WHERE event_id = 'EVT-000001'",
        )

        code = main(
            [
                "timeline",
                mine[0].correlation_id,
                "--database-url",
                migrated.gateway_url,
            ]
        )

        captured = capsys.readouterr()
        assert code == 1
        assert json.loads(captured.out)["correlation_id"] == mine[0].correlation_id
        assert "the chain is broken" in captured.err
        assert "EVT-000001: event_hash does not match its content" in captured.err

    def test_an_action_with_no_events_fails(self, migrated, store, trail, capsys):
        for event in trail():
            store.record(event)
        missing = "9b0c4c55-0c9d-4a64-9e5d-4f2d4d8a7a11"

        code = main(["timeline", missing, "--database-url", migrated.gateway_url])

        captured = capsys.readouterr()
        assert code == 1
        assert captured.out == ""
        assert f"No audit events for {missing}." in captured.err


def test_commands_explain_a_missing_or_unreachable_database(monkeypatch, capsys):
    monkeypatch.delenv("AUDIT_DATABASE_URL", raising=False)
    monkeypatch.delenv("AUDIT_ADMIN_DATABASE_URL", raising=False)

    assert main(["verify-chain"]) == 2
    assert main(["timeline", "9b0c4c55-0c9d-4a64-9e5d-4f2d4d8a7a11"]) == 2
    assert main(["migrate"]) == 2
    assert (
        main(["verify-chain", "--database-url", "postgresql://x:y@127.0.0.1:1/z"]) == 2
    )
    err = capsys.readouterr().err
    assert "AUDIT_DATABASE_URL is not set" in err
    assert "must both be set" in err
    assert "could not be reached" in err
