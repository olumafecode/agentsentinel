"""Reads the audit trail as audit_reader, which may only read events (ADR-022).

Administrators see every event. Approvers see one thing from it: the explanation
the explanation service gave for a held action (ADR-019), shown next to the request
so they read the policy that applies in plain English (RAP-4.2).
"""

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol, Self

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout

from sentinel_contracts import AuditEventType

EXPLANATION = AuditEventType.EXPLANATION_GENERATED.value
EVENT_TYPES = tuple(kind.value for kind in AuditEventType)
_COLUMNS = (
    "position, event_id, correlation_id, event_type, actor, decision,"
    " policy_version, model_version, payload, created_at"
)


class AuditUnavailable(Exception):
    """The audit trail could not be read."""


@dataclass(frozen=True)
class AuditRow:
    """One event of the audit trail, as the dashboard shows it."""

    position: int
    event_id: str
    correlation_id: str
    event_type: str
    actor: str
    decision: str | None
    policy_version: str | None
    model_version: str | None
    payload: dict[str, Any]
    created_at: datetime


class AuditReader(Protocol):
    def events(
        self,
        *,
        correlation_id: str | None = None,
        event_type: str | None = None,
        before: int | None = None,
        limit: int = 50,
    ) -> list[AuditRow]:
        """The newest events first, before the event at position ``before``."""
        ...

    def explanations(self, correlation_id: str) -> list[dict[str, Any]]:
        """The explanations recorded for the action, oldest first: the one for the
        hold, then the one for the outcome once it is settled."""
        ...

    def ready(self) -> bool: ...

    def close(self) -> None: ...


class PostgresAuditReader:
    def __init__(self, pool: ConnectionPool) -> None:
        self._pool = pool

    @classmethod
    def connect(cls, url: str, *, timeout_seconds: float = 5.0) -> Self:
        pool = ConnectionPool(
            url,
            min_size=1,
            max_size=4,
            timeout=timeout_seconds,
            open=False,
            name="dashboard-audit",
            kwargs={"row_factory": dict_row, "autocommit": True},
        )
        pool.open(wait=False)
        return cls(pool)

    def events(
        self,
        *,
        correlation_id: str | None = None,
        event_type: str | None = None,
        before: int | None = None,
        limit: int = 50,
    ) -> list[AuditRow]:
        rows = self._query(
            f"SELECT {_COLUMNS} FROM audit.events"
            " WHERE (%(cid)s::text IS NULL OR correlation_id = %(cid)s)"
            " AND (%(type)s::text IS NULL OR event_type = %(type)s)"
            " AND (%(before)s::bigint IS NULL OR position < %(before)s)"
            " ORDER BY position DESC LIMIT %(limit)s",
            {
                "cid": correlation_id,
                "type": event_type,
                "before": before,
                "limit": limit,
            },
        )
        return [AuditRow(**row) for row in rows]

    def explanations(self, correlation_id: str) -> list[dict[str, Any]]:
        rows = self._query(
            "SELECT payload FROM audit.events"
            " WHERE correlation_id = %s AND event_type = %s ORDER BY position",
            (correlation_id, EXPLANATION),
        )
        return [row["payload"] for row in rows]

    def ready(self) -> bool:
        try:
            self._query("SELECT 1 FROM audit.events LIMIT 1", ())
        except AuditUnavailable:
            return False
        return True

    def close(self) -> None:
        self._pool.close()

    def _query(self, statement: str, params: Any) -> list[dict[str, Any]]:
        with self._connection() as conn:
            return conn.execute(statement, params).fetchall()

    @contextmanager
    def _connection(self) -> Iterator[psycopg.Connection[dict[str, Any]]]:
        try:
            with self._pool.connection() as conn:
                yield conn
        except (psycopg.Error, PoolTimeout) as exc:
            raise AuditUnavailable("the audit trail could not be read") from exc


class MemoryAuditReader:
    """Events held in memory, for tests and for a dashboard without a database."""

    def __init__(self, rows: Iterable[AuditRow] = ()) -> None:
        self.rows = list(rows)

    def events(
        self,
        *,
        correlation_id: str | None = None,
        event_type: str | None = None,
        before: int | None = None,
        limit: int = 50,
    ) -> list[AuditRow]:
        found = [
            row
            for row in sorted(self.rows, key=lambda row: row.position, reverse=True)
            if (correlation_id is None or row.correlation_id == correlation_id)
            and (event_type is None or row.event_type == event_type)
            and (before is None or row.position < before)
        ]
        return found[:limit]

    def explanations(self, correlation_id: str) -> list[dict[str, Any]]:
        found = self.events(correlation_id=correlation_id, event_type=EXPLANATION)
        return [row.payload for row in reversed(found)]

    def ready(self) -> bool:
        return True

    def close(self) -> None:
        pass
