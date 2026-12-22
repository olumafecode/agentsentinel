"""The correlation ID record behind idempotent decisions (US-18.5), in memory and in
PostgreSQL (US-23b.1, ADR-028). The PostgreSQL record is tested here against a table
in memory that answers as AuditStore does; tests/acceptance runs it on PostgreSQL."""

import threading
import uuid
from datetime import UTC, datetime, timedelta

import psycopg
import pytest

from sentinel_audit.store import AuditStore
from sentinel_contracts import ActionOutcome, Decision, GovernanceDecision, ReasonCode
from sentinel_gateway.audit import InMemoryAuditSink
from sentinel_gateway.decisions import (
    CorrelationConflict,
    DecisionInProgress,
    DecisionRecordUnavailable,
    DecisionStore,
    StoreDecisions,
    decisions_for,
)


class Clock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


def outcome(correlation_id):
    return ActionOutcome(
        decision=GovernanceDecision(
            correlation_id=correlation_id,
            decision=Decision.BLOCK,
            reason_codes=[ReasonCode.UNKNOWN_TOOL],
            summary="Blocked.",
            decided_at=datetime(2027, 1, 15, tzinfo=UTC),
        )
    )


class Producer:
    """Counts how often the store asked for a new outcome."""

    def __init__(self, correlation_id):
        self.correlation_id = correlation_id
        self.calls = 0

    def __call__(self):
        self.calls += 1
        return outcome(self.correlation_id)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def store(clock):
    return DecisionStore(retention_seconds=60, capacity=3, clock=clock)


def new_id():
    return str(uuid.uuid4())


def test_the_first_request_is_produced_and_repeats_are_served_from_the_store(store):
    cid = new_id()
    produce = Producer(cid)

    first, first_replayed = store.run_once(cid, "fp", produce)
    second, second_replayed = store.run_once(cid, "fp", produce)

    assert (first_replayed, second_replayed) == (False, True)
    assert second is first
    assert produce.calls == 1


def test_a_different_fingerprint_for_a_known_id_is_a_conflict(store):
    cid = new_id()
    store.run_once(cid, "fp", Producer(cid))

    with pytest.raises(CorrelationConflict) as caught:
        store.run_once(cid, "another", Producer(cid))
    assert caught.value.correlation_id == cid


def test_nothing_is_kept_when_producing_fails(store):
    cid = new_id()

    def explode():
        raise RuntimeError("audit down")

    with pytest.raises(RuntimeError):
        store.run_once(cid, "fp", explode)
    assert len(store) == 0

    _, replayed = store.run_once(cid, "another", Producer(cid))
    assert replayed is False


def test_a_waiting_duplicate_takes_over_when_the_first_attempt_fails(store):
    cid = new_id()
    started = threading.Event()
    release = threading.Event()
    results = []

    def failing():
        started.set()
        release.wait(timeout=5)
        raise RuntimeError("audit down")

    def first():
        with pytest.raises(RuntimeError):
            store.run_once(cid, "fp", failing)

    thread = threading.Thread(target=first)
    thread.start()
    assert started.wait(timeout=5)
    produce = Producer(cid)
    waiter = threading.Thread(
        target=lambda: results.append(store.run_once(cid, "fp", produce))
    )
    waiter.start()
    release.set()
    thread.join(timeout=5)
    waiter.join(timeout=5)

    assert produce.calls == 1
    assert results[0][1] is False
    assert store.run_once(cid, "fp", produce)[1] is True
    assert produce.calls == 1


def test_outcomes_are_forgotten_after_the_retention_period(store, clock):
    cid = new_id()
    store.run_once(cid, "fp", Producer(cid))
    clock.now += 60

    store.run_once(new_id(), "fp", Producer(cid))

    assert len(store) == 1
    _, replayed = store.run_once(cid, "fp", Producer(cid))
    assert replayed is False


def test_the_oldest_outcomes_make_room_when_the_store_is_full(store):
    ids = [new_id() for _ in range(4)]
    for cid in ids:
        store.run_once(cid, "fp", Producer(cid))

    assert len(store) == 3
    assert store.run_once(ids[-1], "fp", Producer(ids[-1]))[1] is True
    assert store.run_once(ids[0], "fp", Producer(ids[0]))[1] is False


@pytest.mark.parametrize("kwargs", [{"retention_seconds": 0}, {"capacity": 0}])
def test_retention_and_capacity_must_be_positive(kwargs):
    with pytest.raises(ValueError):
        DecisionStore(**kwargs)


def test_the_record_in_memory_is_always_ready(store):
    assert store.ready() is True


# The record in PostgreSQL


class Table:
    """gateway.decisions as AuditStore reads and writes it, kept in memory."""

    def __init__(self) -> None:
        self.rows: dict[str, dict] = {}
        self.claims: list[dict] = []
        self.lock = threading.Lock()

    def claim_decision(self, *, correlation_id, fingerprint, claim, at, expired_before):
        self.claims.append({"at": at, "expired_before": expired_before})
        with self.lock:
            for cid in [
                c for c, r in self.rows.items() if r["created_at"] < expired_before
            ]:
                del self.rows[cid]
            self.rows.setdefault(
                correlation_id,
                {
                    "fingerprint": fingerprint,
                    "claim": claim,
                    "outcome": None,
                    "created_at": at,
                },
            )
            return dict(self.rows[correlation_id])

    def decision(self, correlation_id):
        with self.lock:
            row = self.rows.get(correlation_id)
            return dict(row) if row else None

    def keep_decision(self, *, correlation_id, claim, outcome, at):
        with self.lock:
            row = self.rows.get(correlation_id)
            if row is None or row["claim"] != claim or row["outcome"] is not None:
                return False
            row["outcome"] = outcome
            return True

    def release_decision(self, *, correlation_id, claim):
        with self.lock:
            row = self.rows.get(correlation_id)
            if row and row["claim"] == claim and row["outcome"] is None:
                del self.rows[correlation_id]

    def decisions_ready(self):
        return True

    def held_by_another(self, correlation_id, fingerprint="fp"):
        """Another replica's claim, still being decided."""
        self.rows[correlation_id] = {
            "fingerprint": fingerprint,
            "claim": str(uuid.uuid4()),
            "outcome": None,
            "created_at": datetime(2027, 1, 15, tzinfo=UTC),
        }


class Waiting:
    """A clock that moves on by each wait, and what to do at each one."""

    def __init__(self, at_wait=None) -> None:
        self.now = 0.0
        self.waits = 0
        self.at_wait = at_wait

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.waits += 1
        self.now += seconds
        if self.at_wait is not None:
            self.at_wait(self.waits)


class Down:
    def __getattr__(self, name):
        def fail(*args, **kwargs):
            raise psycopg.OperationalError("connection refused")

        return fail


@pytest.fixture
def table():
    return Table()


@pytest.fixture
def make_shared(table, clock):
    def build(*, waiting=None, records=None, **kwargs):
        waiting = waiting or Waiting()
        return StoreDecisions(
            records or table,
            wait_seconds=kwargs.pop("wait_seconds", 1.0),
            poll_seconds=0.1,
            clock=clock,
            monotonic=waiting.monotonic,
            sleep=waiting.sleep,
            **kwargs,
        )

    return build


def test_the_first_request_is_decided_and_repeats_get_the_stored_outcome(
    make_shared, table
):
    shared = make_shared()
    cid = new_id()
    produce = Producer(cid)

    first, first_replayed = shared.run_once(cid, "fp", produce)
    second, second_replayed = shared.run_once(cid, "fp", produce)

    assert (first_replayed, second_replayed) == (False, True)
    assert second == first
    assert second.model_dump(mode="json") == first.model_dump(mode="json")
    assert produce.calls == 1
    assert table.rows[cid]["outcome"] == first.model_dump(mode="json")


def test_another_request_with_a_used_correlation_id_is_a_conflict(make_shared):
    shared = make_shared()
    cid = new_id()
    shared.run_once(cid, "fp", Producer(cid))

    with pytest.raises(CorrelationConflict) as caught:
        shared.run_once(cid, "another", Producer(cid))
    assert caught.value.correlation_id == cid


def test_a_request_another_replica_is_deciding_waits_for_its_outcome(
    make_shared, table
):
    cid = new_id()
    table.held_by_another(cid)

    def other_replica_decides(waits):
        if waits == 3:
            table.rows[cid]["outcome"] = outcome(cid).model_dump(mode="json")

    waiting = Waiting(other_replica_decides)
    produce = Producer(cid)

    result, replayed = make_shared(waiting=waiting).run_once(cid, "fp", produce)

    assert replayed is True
    assert result == outcome(cid)
    assert produce.calls == 0
    assert waiting.waits == 3


def test_a_different_request_another_replica_is_deciding_is_a_conflict(
    make_shared, table
):
    cid = new_id()
    table.held_by_another(cid, fingerprint="another")

    with pytest.raises(CorrelationConflict):
        make_shared().run_once(cid, "fp", Producer(cid))


def test_a_waiting_request_takes_over_when_the_other_gives_up(make_shared, table):
    cid = new_id()
    table.held_by_another(cid)

    def other_replica_fails(waits):
        if waits == 2:
            del table.rows[cid]

    produce = Producer(cid)
    result, replayed = make_shared(waiting=Waiting(other_replica_fails)).run_once(
        cid, "fp", produce
    )

    assert replayed is False
    assert produce.calls == 1
    assert table.rows[cid]["outcome"] == result.model_dump(mode="json")


def test_a_request_that_waits_too_long_is_refused_and_nothing_runs(make_shared, table):
    cid = new_id()
    table.held_by_another(cid)
    waiting = Waiting()
    produce = Producer(cid)

    with pytest.raises(DecisionInProgress) as caught:
        make_shared(waiting=waiting).run_once(cid, "fp", produce)

    assert caught.value.correlation_id == cid
    assert produce.calls == 0
    assert 1.0 <= waiting.now < 1.2


def test_a_failed_decision_gives_up_its_claim(make_shared, table):
    shared = make_shared()
    cid = new_id()

    def explode():
        raise RuntimeError("audit down")

    with pytest.raises(RuntimeError):
        shared.run_once(cid, "fp", explode)
    assert cid not in table.rows

    _, replayed = shared.run_once(cid, "another", Producer(cid))
    assert replayed is False


def test_the_error_still_shows_when_the_claim_cannot_be_given_up(make_shared, table):
    class NoRelease(Table):
        def release_decision(self, **kwargs):
            raise psycopg.OperationalError("connection lost")

    records = NoRelease()
    cid = new_id()

    def explode():
        raise RuntimeError("audit down")

    with pytest.raises(RuntimeError, match="audit down"):
        make_shared(records=records).run_once(cid, "fp", explode)
    assert records.rows[cid]["outcome"] is None


def test_an_outcome_that_cannot_be_stored_is_returned_and_never_run_again(
    make_shared,
):
    class NoKeep(Table):
        def keep_decision(self, **kwargs):
            raise psycopg.OperationalError("connection lost")

    records = NoKeep()
    cid = new_id()
    produce = Producer(cid)

    result, replayed = make_shared(records=records).run_once(cid, "fp", produce)
    assert (result, replayed) == (outcome(cid), False)

    with pytest.raises(DecisionInProgress):
        make_shared(records=records).run_once(cid, "fp", produce)
    assert produce.calls == 1


def test_nothing_is_decided_when_the_record_cannot_be_used(make_shared):
    cid = new_id()
    produce = Producer(cid)

    with pytest.raises(DecisionRecordUnavailable, match="could not be written"):
        make_shared(records=Down()).run_once(cid, "fp", produce)
    assert produce.calls == 0


def test_a_waiting_request_stops_when_the_record_cannot_be_read(make_shared, table):
    class NoRead(Table):
        def decision(self, correlation_id):
            raise psycopg.OperationalError("connection lost")

    records = NoRead()
    cid = new_id()
    records.held_by_another(cid)
    produce = Producer(cid)

    with pytest.raises(DecisionRecordUnavailable, match="could not be read"):
        make_shared(records=records).run_once(cid, "fp", produce)
    assert produce.calls == 0


def test_claims_are_stamped_by_the_gateway_s_clock_and_last_an_hour(
    make_shared, table, clock
):
    make_shared().run_once(new_id(), "fp", Producer(new_id()))

    at = datetime.fromtimestamp(clock.now, UTC)
    assert table.claims == [{"at": at, "expired_before": at - timedelta(hours=1)}]


def test_the_record_in_postgresql_is_ready_when_its_table_is(make_shared):
    class NotMigrated(Table):
        def decisions_ready(self):
            return False

    assert make_shared().ready() is True
    assert make_shared(records=NotMigrated()).ready() is False


@pytest.mark.parametrize(
    "kwargs",
    [{"retention_seconds": 0}, {"wait_seconds": 0}, {"poll_seconds": 0}],
)
def test_the_times_must_be_positive(table, kwargs):
    with pytest.raises(ValueError):
        StoreDecisions(table, **kwargs)


def test_the_record_follows_the_audit_sink():
    assert isinstance(decisions_for(AuditStore(None)), StoreDecisions)
    assert isinstance(decisions_for(InMemoryAuditSink()), DecisionStore)
