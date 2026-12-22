"""The actions before this one, as the gateway reads them back (US-04.4, ADR-018)."""

import io
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from sentinel_contracts import (
    AuditEventType,
    AuditRecord,
    Decision,
    ProtectedActionRequest,
)
from sentinel_contracts.risk import MAX_HISTORY
from sentinel_gateway.audit import InMemoryAuditSink, JsonLinesAuditSink
from sentinel_gateway.history import (
    NO_ACTIVITY,
    NoHistory,
    RecordedHistory,
    history_for,
)

NOW = datetime(2027, 1, 15, 8, 0, tzinfo=UTC)
SESSION = {
    "session_id": "SES-00000042",
    "customer_id": "CUS-000123",
    "agent_id": "AGT-001",
    "task_type": "account_inquiry",
}


def body(*, at=NOW, tool_name="get_transactions", **changes):
    return {
        "correlation_id": str(uuid.uuid4()),
        "session_id": SESSION["session_id"],
        "agent_id": "AGT-001",
        "customer_scope": SESSION["customer_id"],
        "task_type": "account_inquiry",
        "tool_name": tool_name,
        "arguments": {"customer_id": "CUS-000123", "limit": 2},
        "provenance_labels": {"customer_id": "system"},
        "requested_at": at.isoformat(),
        **changes,
    }


def records(request, decision="ALLOW", *, agent="AGT-001", session=SESSION, at=None):
    """The action_received and decision_made records the gateway writes."""
    received_at = at or datetime.fromisoformat(request["requested_at"])
    common = {"correlation_id": request["correlation_id"], "actor": "sentinel-gateway"}
    return [
        AuditRecord(
            **common,
            event_type=AuditEventType.ACTION_RECEIVED,
            payload={
                "authenticated_agent_id": agent,
                "session": session,
                "session_error": None,
                "request": request,
            },
            created_at=received_at,
        ),
        AuditRecord(
            **common,
            event_type=AuditEventType.DECISION_MADE,
            decision=Decision(decision),
            payload={"reason_codes": ["WITHIN_POLICY"]},
            created_at=received_at,
        ),
    ]


def current(**changes):
    return ProtectedActionRequest.model_validate(body(**changes))


def activity(trail, request=None, *, now=NOW):
    request = request or current()
    return RecordedHistory(lambda: trail).activity(request, agent_id="AGT-001", now=now)


def test_earlier_decided_actions_come_oldest_first_with_their_decisions():
    first = body(at=NOW - timedelta(seconds=90))
    second = body(at=NOW - timedelta(seconds=30), tool_name="get_accounts")
    trail = records(second, "BLOCK") + records(first)

    recent = activity(trail).recent

    assert [a.correlation_id for a in recent] == [
        first["correlation_id"],
        second["correlation_id"],
    ]
    assert [a.decision for a in recent] == [Decision.ALLOW, Decision.BLOCK]


def test_the_action_being_decided_and_undecided_ones_are_left_out():
    request = current()
    undecided = body(at=NOW - timedelta(seconds=5))
    trail = records(request.model_dump(mode="json")) + records(undecided)[:1]

    assert activity(trail, request).recent == ()


def test_another_session_of_the_same_customer_counts_and_another_customer_does_not():
    other_session = {**SESSION, "session_id": "SES-00000041"}
    other_customer = {
        **SESSION,
        "session_id": "SES-00000040",
        "customer_id": "CUS-000456",
    }
    same_customer = body(at=NOW - timedelta(hours=3), session_id="SES-00000041")
    stranger = body(
        at=NOW - timedelta(minutes=1),
        session_id="SES-00000040",
        customer_scope="CUS-000456",
        arguments={"customer_id": "CUS-000456"},
    )
    trail = records(same_customer, session=other_session) + records(
        stranger, session=other_customer
    )

    recent = activity(trail).recent

    assert [a.correlation_id for a in recent] == [same_customer["correlation_id"]]


def test_the_window_is_24_hours_and_includes_its_end():
    inside = body(at=NOW - timedelta(hours=24))
    outside = body(at=NOW - timedelta(hours=24, seconds=1))
    later = body(at=NOW + timedelta(seconds=1))
    trail = records(inside) + records(outside) + records(later)

    recent = activity(trail).recent

    assert [a.correlation_id for a in recent] == [inside["correlation_id"]]


@pytest.mark.parametrize(
    ("agent", "session"),
    [
        ("AGT-002", SESSION),
        ("AGT-001", None),
        ("AGT-001", {**SESSION, "session_id": "SES-00000099"}),
        ("AGT-001", {**SESSION, "customer_id": "CUS-000456"}),
    ],
    ids=["another agent's key", "no session", "another session", "another customer"],
)
def test_an_action_that_only_claimed_the_session_never_enters_its_history(
    agent, session
):
    forged = body(at=NOW - timedelta(seconds=10))

    assert activity(records(forged, "BLOCK", agent=agent, session=session)).recent == ()


def test_at_most_the_most_recent_500_are_kept():
    trail = []
    for second in range(MAX_HISTORY + 20):
        trail += records(body(at=NOW - timedelta(seconds=second + 1)))

    recent = activity(trail).recent

    assert len(recent) == MAX_HISTORY
    assert recent[-1].requested_at == NOW - timedelta(seconds=1)


def test_the_agent_s_actions_in_the_last_minute_are_counted_by_tool():
    trail = []
    for seconds, tool in [
        (60, "issue_refund"),
        (30, "get_accounts"),
        (61, "get_accounts"),
    ]:
        trail += records(body(tool_name=tool), at=NOW - timedelta(seconds=seconds))
    trail += records(body(), agent="AGT-002", at=NOW)
    malformed = records(body(), at=NOW)[0].model_copy(
        update={"payload": {"authenticated_agent_id": "AGT-001", "request": [1]}}
    )

    counts = activity([*trail, malformed]).agent_last_minute

    assert counts == {"issue_refund": 1, "get_accounts": 1, "": 1}


def test_each_sink_gets_the_history_it_can_give():
    memory, lines = InMemoryAuditSink(), JsonLinesAuditSink(io.StringIO())
    request = body(at=NOW - timedelta(seconds=10))
    for event in records(request):
        memory.record(event)
        lines.record(event)

    for sink in (memory, lines):
        recent = history_for(sink).activity(current(), agent_id="AGT-001", now=NOW)
        assert [a.correlation_id for a in recent.recent] == [request["correlation_id"]]

    assert isinstance(history_for(object()), NoHistory)
    assert NoHistory().activity(current(), agent_id="AGT-001", now=NOW) is NO_ACTIVITY


def test_the_local_sink_keeps_only_its_most_recent_records():
    sink = JsonLinesAuditSink(io.StringIO(), keep=3)
    trail = records(body()) + records(body())
    for event in trail:
        sink.record(event)

    assert sink.events == trail[-3:]


class TestThroughTheGateway:
    def test_the_risk_engine_gets_the_session_s_earlier_actions(
        self, evaluate, action, risk, clock
    ):
        first = action()
        evaluate(first)
        clock.advance(5)

        evaluate(action())

        history = risk.requests[-1].history
        assert [past.correlation_id for past in history] == [first["correlation_id"]]
        assert history[0].decision is Decision.ALLOW

    def test_the_history_is_read_once_per_action(self, make_gateway, evaluate, action):
        class CountingSink(InMemoryAuditSink):
            reads = 0

            @property
            def events(self):
                CountingSink.reads += 1
                return super().events

        gateway = make_gateway(audit=CountingSink())

        evaluate(action(), client=gateway)

        # Read once, although both the bank policy and the risk check use it, and
        # once more for the agent's quarantine status.
        assert CountingSink.reads == 2
