"""What the gateway knows about the actions before this one (US-04.4, ADR-018).

Two things, both read from the audit trail, so that every gateway replica sees the
same history and a restart loses none of it:

- ``recent``: the session's earlier actions and the customer's actions from the last
  24 hours, each with the gateway's decision on it, oldest first. The risk engine
  scores an action against these, and the velocity limits count them.
- ``agent_last_minute``: how many actions the agent sent in the last minute, by
  tool, the action being decided included. The per-agent velocity ceilings count
  these.

Only an action that was bound to its session counts in ``recent``: its agent must be
the one that sent it, and its session and customer the ones in its verified session
token. An action that only claimed a session, which the context checks blocked,
never enters that session's history, so a forged request cannot make a real
customer's actions look riskier.

With AUDIT_DATABASE_URL set the history comes from PostgreSQL (StoreHistory).
Without it, it comes from the audit records the sink keeps in memory
(RecordedHistory), which is enough for tests and local runs.
"""

from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Protocol

from pydantic import ValidationError

from sentinel_audit.store import AuditStore
from sentinel_contracts import (
    AuditEventType,
    AuditRecord,
    Decision,
    PastAction,
    ProtectedActionRequest,
)
from sentinel_contracts.risk import MAX_HISTORY

HISTORY_WINDOW = timedelta(hours=24)
"""How far back ``recent`` goes: the longest window any feature or limit uses."""
AGENT_WINDOW = timedelta(minutes=1)
"""The window of the per-agent velocity ceilings."""


@dataclass(frozen=True)
class Activity:
    """The actions before the one being decided."""

    recent: tuple[PastAction, ...] = ()
    agent_last_minute: Mapping[str, int] = field(default_factory=dict)


NO_ACTIVITY = Activity()


class ActionHistory(Protocol):
    """Reads what came before an action."""

    def activity(
        self, request: ProtectedActionRequest, *, agent_id: str, now: datetime
    ) -> Activity:
        """The history for ``request``, sent by ``agent_id`` and received at ``now``."""
        ...


class StoreHistory:
    """History from the audit trail in PostgreSQL."""

    def __init__(self, store: AuditStore) -> None:
        self._store = store

    def activity(
        self, request: ProtectedActionRequest, *, agent_id: str, now: datetime
    ) -> Activity:
        rows = self._store.recent_tool_calls(
            session_id=request.session_id,
            customer_scope=request.customer_scope,
            since=request.requested_at - HISTORY_WINDOW,
            until=request.requested_at,
            exclude=request.correlation_id,
            limit=MAX_HISTORY,
        )
        recent = []
        for row in rows:
            action = _bound_action(
                row, row["authenticated_agent_id"], row["session"], row["decision"]
            )
            if action is not None:
                recent.append(action)
        return Activity(
            recent=_oldest_first(recent),
            agent_last_minute=self._store.agent_actions(
                agent_id=agent_id, since=now - AGENT_WINDOW
            ),
        )


class RecordedHistory:
    """History from audit records kept in memory."""

    def __init__(self, records: Callable[[], Iterable[AuditRecord]]) -> None:
        self._records = records

    def activity(
        self, request: ProtectedActionRequest, *, agent_id: str, now: datetime
    ) -> Activity:
        received: dict[str, AuditRecord] = {}
        decided: dict[str, str] = {}
        agent_last_minute: Counter[str] = Counter()
        for record in self._records():
            payload = record.payload
            if record.event_type is AuditEventType.ACTION_RECEIVED:
                received.setdefault(record.correlation_id, record)
                if (
                    payload.get("authenticated_agent_id") == agent_id
                    and record.created_at >= now - AGENT_WINDOW
                ):
                    agent_last_minute[_tool_name(payload.get("request"))] += 1
            elif (
                record.event_type is AuditEventType.DECISION_MADE
                and record.decision is not None
            ):
                decided.setdefault(record.correlation_id, record.decision.value)

        since = request.requested_at - HISTORY_WINDOW
        recent = []
        for correlation_id, record in received.items():
            if (
                correlation_id == request.correlation_id
                or correlation_id not in decided
            ):
                continue
            body = record.payload.get("request")
            if not isinstance(body, Mapping):
                continue
            action = _bound_action(
                body,
                record.payload.get("authenticated_agent_id"),
                record.payload.get("session"),
                decided[correlation_id],
            )
            if (
                action is not None
                and since <= action.requested_at <= request.requested_at
                and (
                    action.session_id == request.session_id
                    or action.customer_scope == request.customer_scope
                )
            ):
                recent.append(action)
        recent = sorted(recent, key=_newest_first)[:MAX_HISTORY]
        return Activity(
            recent=_oldest_first(recent), agent_last_minute=dict(agent_last_minute)
        )


def history_for(sink: Any) -> ActionHistory:
    """The history that matches an audit sink."""
    if isinstance(sink, AuditStore):
        return StoreHistory(sink)
    if hasattr(type(sink), "events"):
        return RecordedHistory(lambda: sink.events)
    return NoHistory()


class NoHistory:
    """For a sink that keeps nothing to read back: every action looks like the first."""

    def activity(
        self, request: ProtectedActionRequest, *, agent_id: str, now: datetime
    ) -> Activity:
        return NO_ACTIVITY


def _bound_action(
    call: Mapping[str, Any],
    authenticated_agent_id: Any,
    session: Any,
    decision: Any,
) -> PastAction | None:
    """The call as a PastAction if it was bound to its session, else None."""
    if not isinstance(session, Mapping):
        return None
    if not (
        authenticated_agent_id == call.get("agent_id") == session.get("agent_id")
        and call.get("session_id") == session.get("session_id")
        and call.get("customer_scope") == session.get("customer_id")
    ):
        return None
    fields = {
        name: call[name]
        for name in (
            "correlation_id",
            "session_id",
            "agent_id",
            "customer_scope",
            "task_type",
            "tool_name",
            "arguments",
            "provenance_labels",
            "requested_at",
        )
        if name in call
    }
    try:
        return PastAction.model_validate({**fields, "decision": Decision(decision)})
    except (ValidationError, ValueError):
        return None


def _tool_name(request: Any) -> str:
    name = request.get("tool_name") if isinstance(request, Mapping) else None
    return name if isinstance(name, str) else ""


def _newest_first(action: PastAction) -> tuple[float, str]:
    return (-action.requested_at.timestamp(), action.correlation_id)


def _oldest_first(actions: Sequence[PastAction]) -> tuple[PastAction, ...]:
    return tuple(sorted(actions, key=lambda a: (a.requested_at, a.correlation_id)))
