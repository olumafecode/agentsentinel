"""Reads the audit trail as audit_reader, which may only read events (ADR-022).

Administrators see every event. Approvers see one thing from it: the explanation
the explanation service gave for a held action (ADR-019), shown next to the request
so they read the policy that applies in plain English (RAP-4.2).

Incidents are read from the trail too (ADR-024): each is an ``incident_opened``
event, numbered ``INC-`` and its position, and it is closed once an
``incident_closed`` event names it. Every member of staff sees the open critical ones
at the top of every page (US-05.4).

The overview's decision feed reads each ``decision_made`` event with the
``action_received`` event of the same action, so it can say who asked for what
(US-22.1). Its agent panel reads each agent's status as the gateway does: from its
latest ``agent_quarantined`` or ``agent_released`` event (US-22.2, ADR-024).
"""

import logging
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol, Self

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout
from pydantic import ValidationError

from sentinel_contracts import (
    AuditEventType,
    Incident,
    IncidentClosed,
    IncidentOpened,
    IncidentStatus,
)
from sentinel_contracts.audit import split_trace_id
from sentinel_contracts.incidents import MAX_POSITION, incident_id

EXPLANATION = AuditEventType.EXPLANATION_GENERATED.value
EVENT_TYPES = tuple(kind.value for kind in AuditEventType)
OPENED = AuditEventType.INCIDENT_OPENED.value
CLOSED = AuditEventType.INCIDENT_CLOSED.value
RECEIVED = AuditEventType.ACTION_RECEIVED.value
DECIDED = AuditEventType.DECISION_MADE.value
QUARANTINED = AuditEventType.AGENT_QUARANTINED.value
RELEASED = AuditEventType.AGENT_RELEASED.value

log = logging.getLogger("dashboard.audit")
_COLUMNS = (
    "position, event_id, correlation_id, event_type, actor, decision,"
    " policy_version, model_version, payload, created_at,"
    " previous_event_hash, event_hash"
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
    previous_event_hash: str | None = None
    event_hash: str | None = None
    """The event's link in the hash chain, which an action's timeline shows
    (US-06b.2)."""


@dataclass(frozen=True)
class DecisionRow:
    """One decision of the gateway, with what was asked (US-22.1)."""

    position: int
    correlation_id: str
    decided_at: datetime
    decision: str
    reason_codes: list[str]
    summary: str | None
    risk_score: float | None
    risk_band: str | None
    approval_id: str | None
    agent_id: str | None
    tool_name: str | None
    customer_id: str | None


@dataclass(frozen=True)
class AgentRow:
    """One agent as the trail shows it: its latest quarantine or release, and its
    latest action (US-22.2)."""

    agent_id: str
    quarantined: bool
    changed_at: datetime | None
    changed_by: str | None
    cause: str | None
    reason: str | None
    last_action_at: datetime | None
    last_correlation_id: str | None


@dataclass(frozen=True)
class IncidentRow:
    """One incident, from its incident_opened event and the incident_closed event
    that closed it, if one has."""

    incident: Incident
    kind: str
    opened_by: str
    closed_by: str | None = None
    closed_reason: str | None = None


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

    def incidents(
        self,
        *,
        open_only: bool = False,
        severity: str | None = None,
        limit: int = 100,
    ) -> list[IncidentRow]:
        """Incidents, newest first: only open ones with ``open_only``, and only of
        one severity with ``severity``."""
        ...

    def incident(self, incident_id: str) -> IncidentRow | None:
        """One incident by its ID, such as INC-000042, or None."""
        ...

    def decisions(
        self,
        *,
        decision: str | None = None,
        tool: str | None = None,
        risk_band: str | None = None,
        before: int | None = None,
        limit: int = 50,
    ) -> list[DecisionRow]:
        """The gateway's decisions, newest first, each with what was asked: only one
        decision, one tool or one risk band when given, and only those before the
        event at position ``before``."""
        ...

    def agents(self) -> list[AgentRow]:
        """Every agent that has acted or been quarantined, by agent ID."""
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

    def incidents(
        self,
        *,
        open_only: bool = False,
        severity: str | None = None,
        limit: int = 100,
    ) -> list[IncidentRow]:
        rows = self._query(
            _INCIDENTS,
            {
                "position": None,
                "open_only": open_only,
                "severity": severity,
                "limit": limit,
            },
        )
        return _incident_rows(rows)

    def incident(self, incident_id: str) -> IncidentRow | None:
        position = _position(incident_id)
        if position is None:
            return None
        rows = self._query(
            _INCIDENTS,
            {"position": position, "open_only": False, "severity": None, "limit": 1},
        )
        found = _incident_rows(rows)
        return found[0] if found else None

    def decisions(
        self,
        *,
        decision: str | None = None,
        tool: str | None = None,
        risk_band: str | None = None,
        before: int | None = None,
        limit: int = 50,
    ) -> list[DecisionRow]:
        rows = self._query(
            _DECISIONS,
            {
                "decision": decision,
                "tool": tool,
                "band": risk_band,
                "before": before,
                "limit": limit,
            },
        )
        return [_decision_row(row) for row in rows]

    def agents(self) -> list[AgentRow]:
        return [_agent_row(row) for row in self._query(_AGENTS, {})]

    def ready(self) -> bool:
        try:
            with self._pool.connection(timeout=2.0) as conn:
                conn.execute("SELECT 1 FROM audit.events LIMIT 1")
        except (psycopg.Error, PoolTimeout):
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

    def incidents(
        self,
        *,
        open_only: bool = False,
        severity: str | None = None,
        limit: int = 100,
    ) -> list[IncidentRow]:
        rows = sorted(self.rows, key=lambda row: row.position)
        closings: dict[tuple[Any, Any], AuditRow] = {}
        for row in rows:
            if row.event_type == CLOSED:
                key = (row.payload.get("agent_id"), row.payload.get("incident_id"))
                closings.setdefault(key, row)
        found = []
        for row in reversed(rows):
            if row.event_type != OPENED:
                continue
            closing = closings.get(
                (row.payload.get("agent_id"), incident_id(row.position))
            )
            if open_only and closing is not None:
                continue
            if severity is not None and row.payload.get("severity") != severity:
                continue
            found.append(_record(row, closing))
        return _incident_rows(found)[:limit]

    def incident(self, incident_id: str) -> IncidentRow | None:
        if _position(incident_id) is None:
            return None
        found = self.incidents(limit=MAX_POSITION)
        return next((r for r in found if r.incident.incident_id == incident_id), None)

    def decisions(
        self,
        *,
        decision: str | None = None,
        tool: str | None = None,
        risk_band: str | None = None,
        before: int | None = None,
        limit: int = 50,
    ) -> list[DecisionRow]:
        rows = sorted(self.rows, key=lambda row: row.position)
        asked: dict[str, dict[str, Any]] = {}
        for row in rows:
            if row.event_type == RECEIVED:
                asked.setdefault(row.correlation_id, row.payload)
        found = []
        for row in reversed(rows):
            if row.event_type != DECIDED:
                continue
            if before is not None and row.position >= before:
                continue
            shown = _decision_row(
                {
                    "position": row.position,
                    "correlation_id": row.correlation_id,
                    "decision": row.decision,
                    "created_at": row.created_at,
                    "decided": row.payload,
                    "asked": asked.get(row.correlation_id),
                }
            )
            if decision is not None and shown.decision != decision:
                continue
            if tool is not None and shown.tool_name != tool:
                continue
            if risk_band is not None and shown.risk_band != risk_band:
                continue
            found.append(shown)
        return found[:limit]

    def agents(self) -> list[AgentRow]:
        changes: dict[str, AuditRow] = {}
        actions: dict[str, AuditRow] = {}
        for row in sorted(self.rows, key=lambda row: row.position):
            if row.event_type in (QUARANTINED, RELEASED):
                agent = _text(_mapping(row.payload).get("agent_id"))
                if agent is not None:
                    changes[agent] = row
            elif row.event_type == RECEIVED:
                agent = _text(_mapping(row.payload).get("authenticated_agent_id"))
                if agent is not None:
                    actions[agent] = row
        found = []
        for agent in sorted(changes.keys() | actions.keys()):
            change, action = changes.get(agent), actions.get(agent)
            found.append(
                _agent_row(
                    {
                        "agent_id": agent,
                        "change_type": change.event_type if change else None,
                        "changed_at": change.created_at if change else None,
                        "changed_by": change.actor if change else None,
                        "change": change.payload if change else None,
                        "last_action_at": action.created_at if action else None,
                        "last_correlation_id": action.correlation_id
                        if action
                        else None,
                    }
                )
            )
        return found

    def ready(self) -> bool:
        return True

    def close(self) -> None:
        pass


_INCIDENTS = """
SELECT opened.position, opened.actor, opened.payload, opened.created_at,
    closed.actor AS closed_by, closed.payload AS closed_payload,
    closed.created_at AS closed_at
FROM audit.events opened
LEFT JOIN LATERAL (
    SELECT actor, payload, created_at
    FROM audit.events
    WHERE event_type = 'incident_closed'
        AND payload->>'agent_id' = opened.payload->>'agent_id'
        AND payload->>'incident_id' = 'INC-' || lpad(opened.position::text, 6, '0')
    ORDER BY position
    LIMIT 1
) closed ON true
WHERE opened.event_type = 'incident_opened'
    AND (%(position)s::bigint IS NULL OR opened.position = %(position)s)
    AND (NOT %(open_only)s OR closed.created_at IS NULL)
    AND (%(severity)s::text IS NULL OR opened.payload->>'severity' = %(severity)s)
ORDER BY opened.position DESC
LIMIT %(limit)s
"""


_DECISIONS = """
SELECT decided.position, decided.correlation_id, decided.decision,
    decided.created_at, decided.payload AS decided, asked.payload AS asked
FROM audit.events decided
LEFT JOIN LATERAL (
    SELECT payload
    FROM audit.events
    WHERE correlation_id = decided.correlation_id AND event_type = 'action_received'
    ORDER BY position
    LIMIT 1
) asked ON true
WHERE decided.event_type = 'decision_made'
    AND (%(decision)s::text IS NULL OR decided.decision = %(decision)s)
    AND (%(tool)s::text IS NULL OR asked.payload->'request'->>'tool_name' = %(tool)s)
    AND (%(band)s::text IS NULL OR decided.payload->'risk'->>'risk_band' = %(band)s)
    AND (%(before)s::bigint IS NULL OR decided.position < %(before)s)
ORDER BY decided.position DESC
LIMIT %(limit)s
"""


_AGENTS = """
WITH agents AS (
    SELECT payload->>'authenticated_agent_id' AS agent_id
    FROM audit.events
    WHERE event_type = 'action_received'
        AND jsonb_typeof(payload->'authenticated_agent_id') = 'string'
    UNION
    SELECT payload->>'agent_id'
    FROM audit.events
    WHERE event_type IN ('agent_quarantined', 'agent_released')
        AND jsonb_typeof(payload->'agent_id') = 'string'
)
SELECT agents.agent_id, change.event_type AS change_type,
    change.created_at AS changed_at, change.actor AS changed_by,
    change.payload AS change, action.created_at AS last_action_at,
    action.correlation_id AS last_correlation_id
FROM agents
LEFT JOIN LATERAL (
    SELECT event_type, created_at, actor, payload
    FROM audit.events
    WHERE event_type IN ('agent_quarantined', 'agent_released')
        AND payload->>'agent_id' = agents.agent_id
    ORDER BY position DESC
    LIMIT 1
) change ON true
LEFT JOIN LATERAL (
    SELECT created_at, correlation_id
    FROM audit.events
    WHERE event_type = 'action_received'
        AND payload->>'authenticated_agent_id' = agents.agent_id
    ORDER BY position DESC
    LIMIT 1
) action ON true
WHERE agents.agent_id <> ''
ORDER BY agents.agent_id
"""


def _agent_row(record: dict[str, Any]) -> AgentRow:
    """An agent's status from its latest quarantine or release, as the gateway reads
    it (ADR-024), and its latest action."""
    quarantined = record["change_type"] == QUARANTINED
    change = _mapping(record["change"])
    return AgentRow(
        agent_id=record["agent_id"],
        quarantined=quarantined,
        changed_at=record["changed_at"],
        changed_by=record["changed_by"],
        cause=_text(change.get("cause")) if quarantined else None,
        reason=_text(change.get("reason")),
        last_action_at=record["last_action_at"],
        last_correlation_id=record["last_correlation_id"],
    )


def _decision_row(record: dict[str, Any]) -> DecisionRow:
    """A decision and what was asked, from the two events' payloads. A detail the
    events do not hold is left empty, so a malformed request still has a row."""
    decided = _mapping(record["decided"])
    asked = _mapping(record["asked"])
    request = _mapping(asked.get("request"))
    session = _mapping(asked.get("session"))
    risk = _mapping(decided.get("risk"))
    score = risk.get("risk_score")
    codes = decided.get("reason_codes")
    return DecisionRow(
        position=record["position"],
        correlation_id=record["correlation_id"],
        decided_at=record["created_at"],
        decision=record["decision"] or "",
        reason_codes=[c for c in codes if isinstance(c, str)]
        if isinstance(codes, list)
        else [],
        summary=_text(decided.get("summary")),
        risk_score=float(score)
        if isinstance(score, int | float) and not isinstance(score, bool)
        else None,
        risk_band=_text(risk.get("risk_band")),
        approval_id=_text(decided.get("approval_id")),
        agent_id=_text(asked.get("authenticated_agent_id")),
        tool_name=_text(request.get("tool_name")),
        customer_id=_text(session.get("customer_id"))
        or _text(request.get("customer_scope")),
    )


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _record(opened: AuditRow, closing: AuditRow | None) -> dict[str, Any]:
    """An opened event and its closing one, in the shape the database returns."""
    return {
        "position": opened.position,
        "actor": opened.actor,
        "payload": opened.payload,
        "created_at": opened.created_at,
        "closed_by": closing.actor if closing else None,
        "closed_payload": closing.payload if closing else None,
        "closed_at": closing.created_at if closing else None,
    }


def _untraced(payload: Any) -> dict[str, Any]:
    """The payload without its trace ID, which the incident contracts do not have."""
    return split_trace_id(_mapping(payload))[0]


def _incident_rows(records: Iterable[dict[str, Any]]) -> list[IncidentRow]:
    found = []
    for record in records:
        try:
            opened = IncidentOpened.model_validate(_untraced(record["payload"]))
            closed = (
                IncidentClosed.model_validate(_untraced(record["closed_payload"]))
                if record["closed_payload"] is not None
                else None
            )
            incident = Incident(
                incident_id=incident_id(int(record["position"])),
                agent_id=opened.agent_id,
                correlation_ids=opened.correlation_ids,
                severity=opened.severity,
                status=IncidentStatus.CLOSED if closed else IncidentStatus.OPEN,
                summary=opened.summary,
                opened_at=record["created_at"],
                closed_at=record["closed_at"] if closed else None,
            )
        except (ValidationError, ValueError):
            log.warning("incident at position %s could not be read", record["position"])
            continue
        found.append(
            IncidentRow(
                incident=incident,
                kind=opened.kind.value,
                opened_by=record["actor"],
                closed_by=record["closed_by"] if closed else None,
                closed_reason=closed.reason if closed else None,
            )
        )
    return found


def _position(incident_id: str) -> int | None:
    """The position in an incident ID such as INC-000042, or None if it is not one."""
    prefix, _, digits = incident_id.partition("-")
    if prefix != "INC" or len(digits) != 6 or not digits.isdigit():
        return None
    position = int(digits)
    return position if 1 <= position <= MAX_POSITION else None
