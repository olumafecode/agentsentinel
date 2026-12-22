"""Idempotent decisions by correlation ID (US-18.5, NFR-03).

The first request with a correlation ID is evaluated and, if allowed, executed. Its
outcome is kept, and a repeat of the same request gets the same outcome back without
being evaluated or executed again, so an agent that retries after a timeout cannot
cause a second refund. A different request that reuses the correlation ID is refused.

Two identical requests that arrive together are handled one after the other: the
second waits for the first and then receives its outcome.

Outcomes are kept for an hour. Requests older than five minutes are refused anyway
(RequestFreshnessCheck), so an expired record can never be repeated.

With the audit trail in PostgreSQL, the record is there too (StoreDecisions, US-23b.1,
ADR-028), so every gateway replica on the same database shares it: a request that
reaches two replicas is decided once and run once. Without it, the record is in the
gateway's own memory (DecisionStore), which suits one process only (ADR-012).
``decisions_for`` picks the one that matches the audit sink.
"""

import logging
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

import psycopg

from sentinel_audit.store import AuditStore
from sentinel_contracts import ActionOutcome

DEFAULT_RETENTION_SECONDS = 60 * 60
DEFAULT_CAPACITY = 10_000
DEFAULT_WAIT_SECONDS = 12.0
"""How long a request waits for an identical one another request is deciding. Longer
than a decision takes with the default timeouts (OPA 2 s, the risk engine 1 s, the
approval service 3 s, the bank 5 s), and shorter than the 15 seconds Vera waits for
an answer, so she gets HTTP 503 and sends the request again."""
DEFAULT_POLL_SECONDS = 0.1
"""How often a waiting request looks for the outcome in PostgreSQL."""

log = logging.getLogger("sentinel_gateway.decisions")


class CorrelationConflict(Exception):
    """The correlation ID was already used for a different request."""

    def __init__(self, correlation_id: str) -> None:
        super().__init__(
            f"correlation ID {correlation_id} was already used for a different request"
        )
        self.correlation_id = correlation_id


class DecisionInProgress(Exception):
    """An identical request is still being decided, past the time a request waits."""

    def __init__(self, correlation_id: str) -> None:
        super().__init__(f"correlation ID {correlation_id} is still being decided")
        self.correlation_id = correlation_id


class DecisionRecordUnavailable(Exception):
    """The record of decisions could not be read or written, so nothing was decided."""


class DecisionRecord(Protocol):
    def run_once(
        self,
        correlation_id: str,
        fingerprint: str,
        produce: Callable[[], ActionOutcome],
    ) -> tuple[ActionOutcome, bool]:
        """Return the stored outcome for this request, or produce and store a new one."""
        ...

    def ready(self) -> bool:
        """True when the record can be read and written."""
        ...


@dataclass
class _Entry:
    fingerprint: str
    created_at: float
    lock: threading.Lock = field(default_factory=threading.Lock)
    outcome: ActionOutcome | None = None


class DecisionStore:
    """Remembers the outcome for each correlation ID."""

    def __init__(
        self,
        *,
        retention_seconds: float = DEFAULT_RETENTION_SECONDS,
        capacity: int = DEFAULT_CAPACITY,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if retention_seconds <= 0 or capacity <= 0:
            raise ValueError("retention_seconds and capacity must be positive")
        self._retention = retention_seconds
        self._capacity = capacity
        self._clock = clock
        self._entries: dict[str, _Entry] = {}
        self._lock = threading.Lock()

    def run_once(
        self,
        correlation_id: str,
        fingerprint: str,
        produce: Callable[[], ActionOutcome],
    ) -> tuple[ActionOutcome, bool]:
        """Return the stored outcome for this request, or produce and store a new one.

        ``fingerprint`` identifies the request: the same correlation ID with another
        fingerprint raises CorrelationConflict. The second value returned is True when
        the outcome is a stored one. If ``produce`` raises, nothing is stored and the
        request can be tried again.
        """
        while True:
            entry = self._entry_for(correlation_id, fingerprint)
            with entry.lock:
                if entry.outcome is not None:
                    return entry.outcome, True
                with self._lock:
                    still_current = self._entries.get(correlation_id) is entry
                if not still_current:
                    # An earlier attempt failed and gave up its place; start again.
                    continue
                try:
                    entry.outcome = produce()
                except BaseException:
                    with self._lock:
                        self._entries.pop(correlation_id, None)
                    raise
                return entry.outcome, False

    def _entry_for(self, correlation_id: str, fingerprint: str) -> _Entry:
        with self._lock:
            now = self._clock()
            self._evict(now)
            entry = self._entries.get(correlation_id)
            if entry is None:
                entry = _Entry(fingerprint=fingerprint, created_at=now)
                self._entries[correlation_id] = entry
            elif entry.fingerprint != fingerprint:
                raise CorrelationConflict(correlation_id)
            return entry

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)

    def ready(self) -> bool:
        """Always: the record is in memory."""
        return True

    def _evict(self, now: float) -> None:
        # Entries are in arrival order, so the oldest are at the front. One still
        # being produced stops the sweep; it is seconds old and finishes soon.
        while self._entries:
            correlation_id, entry = next(iter(self._entries.items()))
            expired = now - entry.created_at >= self._retention
            over_capacity = len(self._entries) >= self._capacity
            if entry.outcome is None or not (expired or over_capacity):
                return
            del self._entries[correlation_id]


class DecisionTable(Protocol):
    """The record of decisions in PostgreSQL, as ``AuditStore`` reads and writes it."""

    def claim_decision(
        self,
        *,
        correlation_id: str,
        fingerprint: str,
        claim: str,
        at: datetime,
        expired_before: datetime,
    ) -> dict[str, Any] | None: ...

    def decision(self, correlation_id: str) -> dict[str, Any] | None: ...

    def keep_decision(
        self, *, correlation_id: str, claim: str, outcome: dict[str, Any], at: datetime
    ) -> bool: ...

    def release_decision(self, *, correlation_id: str, claim: str) -> None: ...

    def decisions_ready(self) -> bool: ...


class StoreDecisions:
    """The record of decisions in PostgreSQL, shared by every gateway replica that uses
    the same database (US-23b.1, ADR-028).

    The first request with a correlation ID claims it in one transaction, so of two
    requests that arrive together, at one replica or two, exactly one makes the claim.
    That one is decided and, if allowed, run; then its outcome is stored. An identical
    request that finds the claim waits for the outcome, reading it every
    ``poll_seconds``, and gets it back as a stored one. After ``wait_seconds`` without
    one it is refused with DecisionInProgress, and nothing runs; sent again, it finds
    the outcome. A different request that finds the claim is refused with
    CorrelationConflict.

    If deciding fails, the claim is given up, so the request can be tried again. A
    gateway that stops part way through leaves its claim, and every repeat is refused
    until the claim is an hour old: the action may have run, and running it twice is
    the one thing the record exists to prevent. By then the request is too old to be
    run anyway.

    If the record cannot be read or written, the request is refused with
    DecisionRecordUnavailable before anything is decided.
    """

    def __init__(
        self,
        table: DecisionTable,
        *,
        retention_seconds: float = DEFAULT_RETENTION_SECONDS,
        wait_seconds: float = DEFAULT_WAIT_SECONDS,
        poll_seconds: float = DEFAULT_POLL_SECONDS,
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if retention_seconds <= 0 or wait_seconds <= 0 or poll_seconds <= 0:
            raise ValueError(
                "retention_seconds, wait_seconds and poll_seconds must be positive"
            )
        self._table = table
        self._retention = retention_seconds
        self._wait = wait_seconds
        self._poll = poll_seconds
        self._clock = clock
        self._monotonic = monotonic
        self._sleep = sleep

    def run_once(
        self,
        correlation_id: str,
        fingerprint: str,
        produce: Callable[[], ActionOutcome],
    ) -> tuple[ActionOutcome, bool]:
        """Return the stored outcome for this request, or produce and store a new one.

        The second value returned is True when the outcome is a stored one.
        """
        claim = str(uuid.uuid4())
        deadline = self._monotonic() + self._wait
        held = self._claim(correlation_id, fingerprint, claim)
        while True:
            if held is not None:
                if held["claim"] == claim:
                    return self._produce(correlation_id, claim, produce), False
                if held["fingerprint"] != fingerprint:
                    raise CorrelationConflict(correlation_id)
                if held["outcome"] is not None:
                    return ActionOutcome.model_validate(held["outcome"]), True
            if self._monotonic() >= deadline:
                raise DecisionInProgress(correlation_id)
            if held is None:
                # The request that held the ID gave it up; claim it again.
                held = self._claim(correlation_id, fingerprint, claim)
                continue
            self._sleep(self._poll)
            held = self._read(correlation_id)

    def ready(self) -> bool:
        return self._table.decisions_ready()

    def _claim(
        self, correlation_id: str, fingerprint: str, claim: str
    ) -> dict[str, Any] | None:
        now = self._clock()
        try:
            return self._table.claim_decision(
                correlation_id=correlation_id,
                fingerprint=fingerprint,
                claim=claim,
                at=_moment(now),
                expired_before=_moment(now - self._retention),
            )
        except psycopg.Error as exc:
            raise DecisionRecordUnavailable(
                f"the record of decisions could not be written: {exc}"
            ) from exc

    def _read(self, correlation_id: str) -> dict[str, Any] | None:
        try:
            return self._table.decision(correlation_id)
        except psycopg.Error as exc:
            raise DecisionRecordUnavailable(
                f"the record of decisions could not be read: {exc}"
            ) from exc

    def _produce(
        self,
        correlation_id: str,
        claim: str,
        produce: Callable[[], ActionOutcome],
    ) -> ActionOutcome:
        try:
            outcome = produce()
        except BaseException:
            try:
                self._table.release_decision(correlation_id=correlation_id, claim=claim)
            except psycopg.Error:
                log.exception(
                    "the claim on %s was not given up; repeats are refused until "
                    "it is an hour old",
                    correlation_id,
                )
            raise
        try:
            self._table.keep_decision(
                correlation_id=correlation_id,
                claim=claim,
                outcome=outcome.model_dump(mode="json"),
                at=_moment(self._clock()),
            )
        except psycopg.Error:
            # The action is decided, and may have run, so its outcome goes back to
            # the caller. A repeat finds the claim without an outcome and is
            # refused, so the action still runs only once.
            log.exception(
                "the outcome of %s was not stored; repeats are refused until the "
                "claim is an hour old",
                correlation_id,
            )
        return outcome


def decisions_for(
    sink: Any, *, clock: Callable[[], float] = time.time
) -> DecisionRecord:
    """The record of decisions that matches an audit sink: in PostgreSQL beside the
    audit trail, or else in memory."""
    if isinstance(sink, AuditStore):
        return StoreDecisions(sink, clock=clock)
    return DecisionStore(clock=clock)


def _moment(timestamp: float) -> datetime:
    return datetime.fromtimestamp(timestamp, UTC)
