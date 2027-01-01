"""The append-only audit store in PostgreSQL (US-19.2).

The gateway writes through ``AuditStore.record``, which is its audit sink. Each new
event takes the next position in the chain and the hash of the event before it. A
transaction-level lock serialises writers, so the chain stays a single line even
when several gateway threads or replicas write at once.

An ``action_received`` event whose request is well formed also adds a row to
``audit.tool_calls`` in the same transaction.

The gateway also reads recent activity back from the trail (US-04.4, ADR-018):
``recent_tool_calls`` for a session's and a customer's earlier actions with the
gateway's decision on each, and ``agent_actions`` for what an agent proposed in the
last minute. For containment (US-05, ADR-024) it reads ``latest_containment``, an
agent's latest quarantine or release, ``blocked_decisions``, the decisions that
blocked or quarantined the agent's recent actions, and ``open_incidents``, the
incidents about an agent that nobody has closed yet.

Beside the trail, in its own schema, the gateway keeps its record of decisions by
correlation ID (US-23b.1, ADR-028): ``claim_decision`` claims an ID for one request
or returns the row that holds it, ``decision`` reads that row, ``keep_decision``
stores the outcome, and ``release_decision`` gives up a claim whose decision failed.
Rows older than an hour no longer hold their IDs and are removed as new ones come.
"""

import hashlib
import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from itertools import groupby
from operator import itemgetter
from typing import Any, Self

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool
from pydantic import ValidationError

from sentinel_audit.events import (
    GENESIS_HASH,
    StoredEvent,
    ToolCallRecord,
    event_hash,
    event_id_for,
    timestamp_text,
)
from sentinel_contracts import AuditEventType, AuditRecord, ProtectedActionRequest

_CHAIN_LOCK = 7_021_786_416_712_066_002
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_COLUMNS = (
    "position, event_id, correlation_id, event_type, actor, decision, policy_version,"
    " model_version, payload, created_at, previous_event_hash, event_hash"
)

_RECENT_TOOL_CALLS = """
SELECT * FROM (
    SELECT DISTINCT ON (tc.correlation_id)
        tc.correlation_id, tc.session_id, tc.agent_id, tc.customer_scope,
        tc.task_type, tc.tool_name, tc.arguments, tc.provenance_labels,
        tc.requested_at,
        received.payload->>'authenticated_agent_id' AS authenticated_agent_id,
        received.payload->'session' AS session,
        decided.decision
    FROM audit.tool_calls tc
    JOIN audit.events received
        ON received.correlation_id = tc.correlation_id
        AND received.event_type = 'action_received'
    JOIN audit.events decided
        ON decided.correlation_id = tc.correlation_id
        AND decided.event_type = 'decision_made'
    WHERE (tc.session_id = %(session_id)s OR tc.customer_scope = %(customer_scope)s)
        AND tc.requested_at BETWEEN %(since)s AND %(until)s
        AND tc.correlation_id <> %(exclude)s
    ORDER BY tc.correlation_id, received.position, decided.position
) calls
ORDER BY requested_at DESC, correlation_id
LIMIT %(limit)s
"""

# Every action_received event beside the action's tool_calls row. Either side can be
# missing, so a deleted or an added row shows too.
_RECEIVED_AND_STORED = """
SELECT coalesce(received.correlation_id, tc.correlation_id) AS correlation_id,
    received.event_id, received.payload->'request' AS request,
    CASE WHEN tc.correlation_id IS NOT NULL THEN jsonb_build_object(
        'correlation_id', tc.correlation_id,
        'session_id', tc.session_id, 'agent_id', tc.agent_id,
        'customer_scope', tc.customer_scope, 'task_type', tc.task_type,
        'tool_name', tc.tool_name, 'arguments', tc.arguments,
        'provenance_labels', tc.provenance_labels,
        'requested_at', (extract(epoch FROM tc.requested_at) * 1000000)::bigint
    ) END AS stored
FROM (SELECT * FROM audit.events WHERE event_type = 'action_received') received
FULL JOIN audit.tool_calls tc ON tc.correlation_id = received.correlation_id
ORDER BY 1, received.position
"""

_AGENT_ACTIONS = """
SELECT coalesce(payload->'request'->>'tool_name', '') AS tool_name, count(*)
FROM audit.events
WHERE event_type = 'action_received'
    AND created_at >= %(since)s
    AND payload->>'authenticated_agent_id' = %(agent_id)s
GROUP BY 1
"""


_LATEST_CONTAINMENT = """
SELECT position, event_type, created_at
FROM audit.events
WHERE event_type IN ('agent_quarantined', 'agent_released')
    AND payload->>'agent_id' = %(agent_id)s
ORDER BY position DESC
LIMIT 1
"""

_BLOCKED_DECISIONS = """
SELECT decided.position, decided.correlation_id, decided.payload->'checks' AS checks
FROM audit.events decided
WHERE decided.event_type = 'decision_made'
    AND decided.decision IN ('BLOCK', 'QUARANTINE')
    AND decided.created_at >= %(since)s
    AND decided.position > %(after)s
    AND EXISTS (
        SELECT 1 FROM audit.events received
        WHERE received.correlation_id = decided.correlation_id
            AND received.event_type = 'action_received'
            AND received.payload->>'authenticated_agent_id' = %(agent_id)s
    )
ORDER BY decided.position
"""


_OPEN_INCIDENTS = """
SELECT opened.position
FROM audit.events opened
WHERE opened.event_type = 'incident_opened'
    AND opened.payload->>'agent_id' = %(agent_id)s
    AND opened.payload->>'kind' = %(kind)s
    AND NOT EXISTS (
        SELECT 1 FROM audit.events closed
        WHERE closed.event_type = 'incident_closed'
            AND closed.payload->>'agent_id' = %(agent_id)s
            AND closed.payload->>'incident_id'
                = 'INC-' || lpad(opened.position::text, 6, '0')
    )
ORDER BY opened.position
"""


_DECISION = """
SELECT fingerprint, claim::text AS claim, outcome, created_at
FROM gateway.decisions
WHERE correlation_id = %(correlation_id)s
"""

# Removes up to 100 rows that no longer hold their IDs, skipping any another
# gateway is working on, so two gateways never wait for each other here.
_REMOVE_EXPIRED_DECISIONS = """
DELETE FROM gateway.decisions WHERE correlation_id IN (
    SELECT correlation_id FROM gateway.decisions
    WHERE created_at < %(expired_before)s
    ORDER BY created_at
    LIMIT 100
    FOR UPDATE SKIP LOCKED
)
"""


class AuditStore:
    """Reads and appends audit events. Safe to share between threads."""

    def __init__(self, pool: ConnectionPool) -> None:
        self._pool = pool

    @classmethod
    def connect(
        cls,
        url: str,
        *,
        max_connections: int = 10,
        timeout_seconds: float = 5.0,
        wait: bool = False,
    ) -> Self:
        """Open a connection pool.

        By default connections are made in the background, so a gateway can start
        while the database is still starting; it reports not ready until then. With
        ``wait`` the call fails at once if the database cannot be reached.
        """
        pool = ConnectionPool(
            url,
            min_size=1,
            max_size=max_connections,
            timeout=timeout_seconds,
            open=False,
            name="sentinel-audit",
        )
        pool.open(wait=wait, timeout=timeout_seconds)
        return cls(pool)

    def record(self, event: AuditRecord) -> StoredEvent:
        """Append one event to the chain and return it as stored."""
        with self._pool.connection() as conn, conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (_CHAIN_LOCK,))
            last = conn.execute(
                "SELECT position, event_hash FROM audit.events"
                " ORDER BY position DESC LIMIT 1"
            ).fetchone()
            position = last[0] + 1 if last else 1
            stored = _chained(event, position, last[1] if last else GENESIS_HASH)
            if event.event_type is AuditEventType.ACTION_RECEIVED:
                _record_tool_call(conn, event.payload.get("request"))
            conn.execute(
                f"INSERT INTO audit.events ({_COLUMNS})"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    stored.position,
                    stored.event_id,
                    stored.correlation_id,
                    stored.event_type,
                    stored.actor,
                    stored.decision,
                    stored.policy_version,
                    stored.model_version,
                    Jsonb(stored.payload),
                    stored.created_at,
                    stored.previous_event_hash,
                    stored.event_hash,
                ),
            )
        return stored

    def events(self, *, correlation_id: str | None = None) -> Iterator[StoredEvent]:
        """Every event in chain order, or only those for one action."""
        query = f"SELECT {_COLUMNS} FROM audit.events"
        params: tuple[Any, ...] = ()
        if correlation_id is not None:
            query += " WHERE correlation_id = %s"
            params = (correlation_id,)
        query += " ORDER BY position"
        with (
            self._pool.connection() as conn,
            conn.transaction(),
            conn.cursor(name="audit_events", row_factory=dict_row) as cursor,
        ):
            cursor.itersize = 500
            cursor.execute(query, params)
            for row in cursor:
                yield StoredEvent(**row)

    def tool_calls(self) -> Iterator[ToolCallRecord]:
        """Every tool call in ``audit.tool_calls`` beside the request the trail says
        the gateway received for it, for ``verify_tool_calls`` to compare."""
        with (
            self._pool.connection() as conn,
            conn.transaction(),
            conn.cursor(name="audit_tool_calls", row_factory=dict_row) as cursor,
        ):
            cursor.itersize = 500
            cursor.execute(_RECEIVED_AND_STORED)
            rows = groupby(cursor, key=itemgetter("correlation_id"))
            for correlation_id, received in rows:
                found = list(received)
                # The row was written with the first well-formed request.
                event_id, expected = next(
                    (
                        (row["event_id"], columns)
                        for row in found
                        if (columns := _tool_call_columns(row["request"]))
                    ),
                    (None, None),
                )
                if expected:
                    # In microseconds, as the query gives it: an agent can name a time
                    # that is past the year 9999 in UTC, which Python cannot hold.
                    since = expected["requested_at"] - _EPOCH
                    expected["requested_at"] = since // timedelta(microseconds=1)
                stored = found[0]["stored"]
                if expected or stored:
                    yield ToolCallRecord(correlation_id, event_id, expected, stored)

    def recent_tool_calls(
        self,
        *,
        session_id: str,
        customer_scope: str,
        since: datetime,
        until: datetime,
        exclude: str,
        limit: int,
    ) -> list[dict[str, Any]]:
        """The session's and the customer's decided tool calls requested between
        ``since`` and ``until``, newest first, at most ``limit`` of them.

        Each row has the tool call's columns, the gateway's first decision on it,
        and the authenticated agent and verified session from its action_received
        event, so the caller can tell a bound action from one that only claimed the
        session. ``exclude`` is the correlation ID of the action being decided.
        """
        params = {
            "session_id": session_id,
            "customer_scope": customer_scope,
            "since": since,
            "until": until,
            "exclude": exclude,
            "limit": limit,
        }
        with (
            self._pool.connection() as conn,
            conn.cursor(row_factory=dict_row) as cursor,
        ):
            cursor.execute(_RECENT_TOOL_CALLS, params)
            return list(cursor.fetchall())

    def agent_actions(self, *, agent_id: str, since: datetime) -> dict[str, int]:
        """How many actions the authenticated agent sent from ``since`` on, by tool.

        Counted from action_received events, by the gateway's clock, so the action
        being decided is included once its action_received event is written. A
        request with no tool name counts under "".
        """
        with self._pool.connection() as conn:
            rows = conn.execute(
                _AGENT_ACTIONS, {"agent_id": agent_id, "since": since}
            ).fetchall()
        return {tool_name: int(count) for tool_name, count in rows}

    def latest_containment(self, agent_id: str) -> dict[str, Any] | None:
        """The agent's latest ``agent_quarantined`` or ``agent_released`` event, as
        its position, event_type and created_at, or None if it has neither."""
        with (
            self._pool.connection() as conn,
            conn.cursor(row_factory=dict_row) as cursor,
        ):
            cursor.execute(_LATEST_CONTAINMENT, {"agent_id": agent_id})
            return cursor.fetchone()

    def blocked_decisions(
        self, *, agent_id: str, since: datetime, after: int
    ) -> list[dict[str, Any]]:
        """The decisions that blocked or quarantined an action the authenticated
        agent sent, made from ``since`` on, by the gateway's clock, and after
        position ``after``, oldest first.

        Each row has the decision_made event's position and correlation ID, and the
        result of each check that judged the action (``checks``), so the caller can
        tell which blocks count towards a quarantine.
        """
        params = {"agent_id": agent_id, "since": since, "after": after}
        with (
            self._pool.connection() as conn,
            conn.cursor(row_factory=dict_row) as cursor,
        ):
            cursor.execute(_BLOCKED_DECISIONS, params)
            return list(cursor.fetchall())

    def open_incidents(self, *, agent_id: str, kind: str) -> list[int]:
        """Positions of the ``incident_opened`` events of this kind about the agent
        that no ``incident_closed`` has closed, oldest first. An incident's ID is
        ``INC-`` and its position (ADR-024)."""
        with self._pool.connection() as conn:
            rows = conn.execute(
                _OPEN_INCIDENTS, {"agent_id": agent_id, "kind": kind}
            ).fetchall()
        return [int(position) for (position,) in rows]

    def claim_decision(
        self,
        *,
        correlation_id: str,
        fingerprint: str,
        claim: str,
        at: datetime,
        expired_before: datetime,
    ) -> dict[str, Any] | None:
        """Claim ``correlation_id`` for one request, or find the request that holds it.

        Returns the row that holds the ID after this call: with ``claim`` when this
        call made it, or the claim of the request that came first. Each row has the
        request's ``fingerprint``, its ``claim``, its ``outcome`` (None until it is
        decided) and when it was claimed (``created_at``). A row claimed before
        ``expired_before`` no longer holds its ID. Returns None in the rare case that
        the request holding the ID gives up its claim while this call reads it.
        """
        params = {
            "correlation_id": correlation_id,
            "fingerprint": fingerprint,
            "claim": claim,
            "at": at,
            "expired_before": expired_before,
        }
        with self._pool.connection() as conn:
            conn.execute(_REMOVE_EXPIRED_DECISIONS, params)
        with (
            self._pool.connection() as conn,
            conn.transaction(),
            conn.cursor(row_factory=dict_row) as cursor,
        ):
            cursor.execute(
                "DELETE FROM gateway.decisions"
                " WHERE correlation_id = %(correlation_id)s"
                " AND created_at < %(expired_before)s",
                params,
            )
            cursor.execute(
                "INSERT INTO gateway.decisions"
                " (correlation_id, fingerprint, claim, created_at)"
                " VALUES (%(correlation_id)s, %(fingerprint)s, %(claim)s, %(at)s)"
                " ON CONFLICT (correlation_id) DO NOTHING",
                params,
            )
            cursor.execute(_DECISION, params)
            return cursor.fetchone()

    def decision(self, correlation_id: str) -> dict[str, Any] | None:
        """The row that holds ``correlation_id``, as ``claim_decision`` returns it, or
        None when no request holds it."""
        with (
            self._pool.connection() as conn,
            conn.cursor(row_factory=dict_row) as cursor,
        ):
            cursor.execute(_DECISION, {"correlation_id": correlation_id})
            return cursor.fetchone()

    def keep_decision(
        self,
        *,
        correlation_id: str,
        claim: str,
        outcome: dict[str, Any],
        at: datetime,
    ) -> bool:
        """Store the outcome of the claimed request. False if the claim is gone."""
        with self._pool.connection() as conn:
            cursor = conn.execute(
                "UPDATE gateway.decisions SET outcome = %s, decided_at = %s"
                " WHERE correlation_id = %s AND claim = %s AND outcome IS NULL",
                (Jsonb(outcome), at, correlation_id, claim),
            )
            return cursor.rowcount == 1

    def release_decision(self, *, correlation_id: str, claim: str) -> None:
        """Give up a claim whose request was not decided, so the ID is free again."""
        with self._pool.connection() as conn:
            conn.execute(
                "DELETE FROM gateway.decisions"
                " WHERE correlation_id = %s AND claim = %s AND outcome IS NULL",
                (correlation_id, claim),
            )

    def decisions_ready(self) -> bool:
        """True when the database answers and the record of decisions can be read."""
        try:
            with self._pool.connection(timeout=2.0) as conn:
                conn.execute("SELECT 1 FROM gateway.decisions LIMIT 0")
        except psycopg.Error:
            return False
        return True

    @contextmanager
    def exclusive(self, name: str) -> Iterator[bool]:
        """Hold a lock named ``name`` across every process that uses this database,
        while the block runs. Yields False at once, without waiting, when another
        holds it. The gateway takes one per held action it settles, so two gateways
        never pay the same approved action (settlement.py)."""
        key = int.from_bytes(
            hashlib.sha256(name.encode("utf-8")).digest()[:8], "big", signed=True
        )
        with self._pool.connection() as conn:
            autocommit = conn.autocommit
            conn.autocommit = True
            try:
                row = conn.execute("SELECT pg_try_advisory_lock(%s)", (key,)).fetchone()
                held = bool(row and row[0])
                try:
                    yield held
                finally:
                    if held:
                        conn.execute("SELECT pg_advisory_unlock(%s)", (key,))
            finally:
                conn.autocommit = autocommit

    def ready(self) -> bool:
        """True when the database answers and the audit tables can be read."""
        try:
            with self._pool.connection(timeout=2.0) as conn:
                conn.execute("SELECT 1 FROM audit.events LIMIT 0")
        except psycopg.Error:
            return False
        return True

    def close(self) -> None:
        self._pool.close()


def _chained(event: AuditRecord, position: int, previous_hash: str) -> StoredEvent:
    created_at = event.created_at.astimezone(UTC)
    fields = {
        "event_id": event_id_for(position),
        "correlation_id": event.correlation_id,
        "event_type": event.event_type.value,
        "actor": event.actor,
        "decision": event.decision.value if event.decision else None,
        "policy_version": event.policy_version,
        "model_version": event.model_version,
        "payload": _as_postgresql_returns(event.model_dump(mode="json")["payload"]),
        "created_at": timestamp_text(created_at),
        "previous_event_hash": previous_hash,
    }
    return StoredEvent(
        position=position,
        **{**fields, "created_at": created_at},
        event_hash=event_hash(fields),
    )


def _as_postgresql_returns(value: Any) -> Any:
    """JSON values as ``jsonb`` gives them back. It keeps what a number is worth, not how
    it was written: 1e16 returns as 10000000000000000 and -0.0 as 0.0. The hash has to
    cover the form that is read back, or an untouched event would look changed."""
    if isinstance(value, float):
        number = json.loads(format(Decimal(repr(value)), "f"))
        return number or abs(number)
    if isinstance(value, dict):
        return {name: _as_postgresql_returns(item) for name, item in value.items()}
    if isinstance(value, list):
        return [_as_postgresql_returns(item) for item in value]
    return value


def _tool_call_columns(request: Any) -> dict[str, Any] | None:
    """The row ``audit.tool_calls`` holds for this request, or None for a request that
    is not well formed, which gets no row."""
    try:
        call = ProtectedActionRequest.model_validate(request)
    except ValidationError:
        return None
    data = call.model_dump(mode="json")
    return {**data, "requested_at": call.requested_at}


def _record_tool_call(conn: Any, request: Any) -> None:
    row = _tool_call_columns(request)
    if row is None:
        return
    conn.execute(
        "INSERT INTO audit.tool_calls (correlation_id, session_id, agent_id,"
        " customer_scope, task_type, tool_name, arguments, provenance_labels,"
        " requested_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
        " ON CONFLICT (correlation_id) DO NOTHING",
        (
            row["correlation_id"],
            row["session_id"],
            row["agent_id"],
            row["customer_scope"],
            row["task_type"],
            row["tool_name"],
            Jsonb(row["arguments"]),
            Jsonb(row["provenance_labels"]),
            row["requested_at"],
        ),
    )
