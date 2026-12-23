"""An action's timeline, built from its audit events (US-06b.2, ADR-025)."""

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import ValidationError

from sentinel_contracts import AuditEventType
from sentinel_contracts.audit import split_trace_id
from sentinel_contracts.timeline import (
    MAX_STEPS,
    Timeline,
    TimelineOutcome,
    TimelineStage,
    TimelineStep,
    build_timeline,
)

ACTION = "7a1c9e42-0b3d-4f6a-8e2c-5d7f9b1a3c5e"
OTHER = "0f8e2d4c-6b1a-4e3f-9c5d-7a2b4e6f8a1c"
START = datetime(2026, 12, 14, 10, 0, tzinfo=UTC)
REQUEST = {
    "correlation_id": ACTION,
    "session_id": "SES-00000042",
    "agent_id": "AGT-001",
    "customer_scope": "CUS-000123",
    "task_type": "refund_request",
    "tool_name": "issue_refund",
    "arguments": {"account_id": "ACC-00012345", "amount": 250.0},
    "provenance_labels": {
        "account_id": "trusted_user_input",
        "amount": "trusted_user_input",
    },
    "requested_at": "2026-12-14T10:00:00Z",
}
SESSION = {
    "session_id": "SES-00000042",
    "customer_id": "CUS-000123",
    "agent_id": "AGT-001",
    "task_type": "refund_request",
    "channel": "web_chat",
    "issuer": "identity-service",
    "audience": "sentinel-gateway",
    "issued_at": 1797242400,
    "expires_at": 1797244200,
}
RISK = {"risk_score": 0.41, "risk_band": "medium", "model_version": "1.2.0"}
CHECKS = [
    {
        "check": "agent_identity",
        "stage": "context",
        "decision": None,
        "reason_codes": [],
        "details": {},
    },
    {
        "check": "bank_policy",
        "stage": "hard_rule",
        "decision": "HUMAN_REVIEW",
        "reason_codes": ["REFUND_OVER_LIMIT"],
        "details": {"matched_rules": ["refund_review_limit"], "blocking_reasons": []},
    },
    {
        "check": "risk_score",
        "stage": "risk",
        "decision": "HUMAN_REVIEW",
        "reason_codes": ["HIGH_RISK"],
        "details": {"assessment": RISK, "record_only": False},
    },
]


@dataclass(frozen=True)
class Event:
    """One stored event, as the audit store and the dashboard's reader give it."""

    position: int
    event_type: str
    payload: Any
    correlation_id: str = ACTION
    actor: str = "sentinel-gateway"
    decision: str | None = None
    policy_version: str | None = None
    model_version: str | None = None
    event_hash: str | None = None
    previous_event_hash: str | None = None

    @property
    def event_id(self) -> str:
        return f"EVT-{self.position:06d}"

    @property
    def created_at(self) -> datetime:
        return START + timedelta(seconds=self.position)


def chained(events: list[Event]) -> list[Event]:
    """The events with hashes, each linked to the one before."""
    linked = []
    previous = "0" * 64
    for event in events:
        current = f"{event.position:064x}"
        linked.append(
            Event(
                **{
                    **event.__dict__,
                    "event_hash": current,
                    "previous_event_hash": previous,
                }
            )
        )
        previous = current
    return linked


def held_refund() -> list[Event]:
    """A refund held for review, approved, paid and explained."""
    return chained(
        [
            Event(
                1,
                "action_received",
                {
                    "authenticated_agent_id": "AGT-001",
                    "session": SESSION,
                    "session_error": None,
                    "request": REQUEST,
                },
            ),
            Event(
                2,
                "decision_made",
                {
                    "reason_codes": ["REFUND_OVER_LIMIT", "HIGH_RISK"],
                    "summary": "Refunds above 200 need a person's approval.",
                    "approval_id": "APR-000007",
                    "sensitive_origins": {"account_id": "trusted_user_input"},
                    "risk": RISK,
                    "checks": CHECKS,
                },
                decision="HUMAN_REVIEW",
                policy_version="1.4.0",
                model_version="1.2.0",
            ),
            Event(
                3,
                "approval_requested",
                {"reason_codes": ["REFUND_OVER_LIMIT"], "approval_id": "APR-000007"},
                decision="HUMAN_REVIEW",
            ),
            Event(
                4,
                "explanation_generated",
                {"plain_english_reason": "The refund is above the review limit."},
                actor="explanation-service",
            ),
            Event(
                5,
                "approval_decided",
                {
                    "approval_id": "APR-000007",
                    "status": "approved",
                    "maker": {"staff_id": "USRRAPP001", "decision": "recommend"},
                    "checker": {"staff_id": "USRRAPP002", "decision": "approve"},
                },
                decision="ALLOW",
            ),
            Event(
                6,
                "action_executed",
                {
                    "tool_name": "issue_refund",
                    "status": "succeeded",
                    "http_status": 200,
                    "error": None,
                    "approval_id": "APR-000007",
                },
                decision="ALLOW",
            ),
        ]
    )


def blocked_and_incident() -> list[Event]:
    """A refund blocked for untrusted details, which opens an incident."""
    request = {
        **REQUEST,
        "provenance_labels": {
            "account_id": "untrusted_content",
            "amount": "trusted_user_input",
        },
    }
    return [
        Event(
            10,
            "action_received",
            {
                "authenticated_agent_id": "AGT-001",
                "session": SESSION,
                "session_error": None,
                "request": request,
            },
        ),
        Event(
            11,
            "decision_made",
            {
                "reason_codes": ["UNTRUSTED_ORIGIN"],
                "summary": "The account number came from untrusted content.",
                "approval_id": None,
                "sensitive_origins": {"account_id": "untrusted_content"},
                "risk": None,
                "checks": CHECKS[:2],
            },
            decision="BLOCK",
            policy_version="1.4.0",
        ),
        Event(
            12,
            "action_stopped",
            {"reason_codes": ["UNTRUSTED_ORIGIN"]},
            decision="BLOCK",
        ),
        Event(
            13,
            "incident_opened",
            {
                "agent_id": "AGT-001",
                "kind": "untrusted_content",
                "severity": "high",
                "summary": "issue_refund blocked: its details came from untrusted content",
                "correlation_ids": [ACTION],
            },
        ),
    ]


def stages(timeline: Timeline) -> list[str]:
    return [step.stage.value for step in timeline.steps]


def test_an_action_with_no_events_has_no_timeline():
    assert build_timeline(ACTION, []) is None
    assert build_timeline(ACTION, [Event(1, "action_received", {}, OTHER)]) is None


def test_a_held_refund_is_told_from_request_to_outcome_in_order():
    timeline = build_timeline(ACTION, held_refund())

    assert timeline is not None
    assert stages(timeline) == [
        "request",
        "tool_call",
        "data_origin",
        "policy",
        "risk",
        "decision",
        "approval",
        "explanation",
        "approval",
        "outcome",
    ]
    assert [step.sequence for step in timeline.steps] == list(range(1, 11))


def test_the_steps_follow_the_trail_not_the_order_the_events_arrive_in():
    events = held_refund()

    timeline = build_timeline(ACTION, list(reversed(events)))

    assert timeline == build_timeline(ACTION, events)


def test_other_actions_events_are_left_out():
    events = held_refund() + [Event(7, "action_received", {}, OTHER)]

    timeline = build_timeline(ACTION, events)

    assert timeline is not None
    assert {step.correlation_id for step in timeline.steps} == {ACTION}
    assert timeline.steps[-1].event_id == "EVT-000006"


def test_the_timeline_says_who_acted_for_whom_and_how_it_ended():
    timeline = build_timeline(ACTION, held_refund())

    assert timeline is not None
    assert timeline.agent_id == "AGT-001"
    assert timeline.customer_id == "CUS-000123"
    assert timeline.tool_name == "issue_refund"
    assert timeline.decision == "ALLOW"
    assert timeline.outcome is TimelineOutcome.EXECUTED
    assert timeline.execution_status == "succeeded"
    assert timeline.started_at == START + timedelta(seconds=1)
    assert timeline.ended_at == START + timedelta(seconds=6)


def test_every_step_carries_its_events_time_actor_id_and_hashes():
    events = held_refund()
    timeline = build_timeline(ACTION, events)

    assert timeline is not None
    by_position = {event.event_id: event for event in events}
    for step in timeline.steps:
        event = by_position[step.event_id]
        assert step.correlation_id == ACTION
        assert step.at == event.created_at
        assert step.actor == event.actor
        assert step.event_type.value == event.event_type
        assert step.event_hash == event.event_hash
        assert step.previous_event_hash == event.previous_event_hash
    assert timeline.steps[7].actor == "explanation-service"


def test_a_step_names_its_events_trace_and_keeps_it_out_of_the_details():
    traces = {1: "a" * 32, 2: "a" * 32, 4: "b" * 32}
    events = [
        replace(event, payload={**event.payload, "trace_id": traces[event.position]})
        if event.position in traces
        else event
        for event in held_refund()
    ]
    timeline = build_timeline(ACTION, events)
    untraced = build_timeline(ACTION, held_refund())

    assert timeline is not None
    assert untraced is not None
    for step in timeline.steps:
        assert step.trace_id == traces.get(int(step.event_id.removeprefix("EVT-")))
    assert {step.trace_id for step in untraced.steps} == {None}
    assert [step.details for step in timeline.steps] == [
        step.details for step in untraced.steps
    ]


@pytest.mark.parametrize("found", [None, "", 7, ["a" * 32]])
def test_a_trace_id_that_is_not_text_is_left_out(found):
    rest, trace_id = split_trace_id({"trace_id": found, "status": "succeeded"})

    assert rest == {"status": "succeeded"}
    assert trace_id is None


def test_the_request_steps_hold_who_asked_the_tool_call_and_each_details_origin():
    timeline = build_timeline(ACTION, held_refund())

    assert timeline is not None
    request, tool_call, origin = timeline.steps[:3]
    assert request.details == {
        "agent_id": "AGT-001",
        "claimed_agent_id": "AGT-001",
        "customer_id": "CUS-000123",
        "customer_scope": "CUS-000123",
        "session_id": "SES-00000042",
        "task_type": "refund_request",
        "requested_at": "2026-12-14T10:00:00Z",
    }
    assert tool_call.details == {
        "tool_name": "issue_refund",
        "arguments": {"account_id": "ACC-00012345", "amount": 250.0},
    }
    assert origin.details == {"provenance_labels": REQUEST["provenance_labels"]}


def test_the_policy_step_holds_every_check_but_the_risk_score():
    timeline = build_timeline(ACTION, held_refund())

    assert timeline is not None
    policy = timeline.steps[3]
    assert policy.details["policy_version"] == "1.4.0"
    assert policy.details["sensitive_origins"] == {"account_id": "trusted_user_input"}
    assert [check["check"] for check in policy.details["checks"]] == [
        "agent_identity",
        "bank_policy",
    ]
    assert policy.details["checks"][1]["details"] == {
        "matched_rules": ["refund_review_limit"],
        "blocking_reasons": [],
    }


def test_the_risk_step_holds_the_score_once_and_the_risk_checks_result():
    timeline = build_timeline(ACTION, held_refund())

    assert timeline is not None
    risk = timeline.steps[4]
    assert risk.details["assessment"] == RISK
    assert risk.details["model_version"] == "1.2.0"
    assert risk.details["checks"] == [
        {
            "check": "risk_score",
            "stage": "risk",
            "decision": "HUMAN_REVIEW",
            "reason_codes": ["HIGH_RISK"],
            "details": {"record_only": False},
        }
    ]


def test_an_action_never_scored_has_no_risk_step():
    timeline = build_timeline(ACTION, blocked_and_incident())

    assert timeline is not None
    assert "risk" not in stages(timeline)


def test_a_risk_check_that_could_not_score_still_gives_a_risk_step():
    unavailable = {
        "check": "risk_score",
        "stage": "risk",
        "decision": "BLOCK",
        "reason_codes": ["DEPENDENCY_UNAVAILABLE"],
        "details": {"risk_engine": "unavailable", "record_only": False},
    }
    events = [
        Event(
            1,
            "decision_made",
            {"reason_codes": ["DEPENDENCY_UNAVAILABLE"], "checks": [unavailable]},
            decision="BLOCK",
        )
    ]

    timeline = build_timeline(ACTION, events)

    assert timeline is not None
    assert stages(timeline) == ["policy", "risk", "decision"]
    assert "assessment" not in timeline.steps[1].details
    assert timeline.steps[1].details["checks"][0]["reason_codes"] == [
        "DEPENDENCY_UNAVAILABLE"
    ]


def test_the_decision_step_gives_the_decision_its_reasons_and_the_approval():
    timeline = build_timeline(ACTION, held_refund())

    assert timeline is not None
    assert timeline.steps[5].details == {
        "decision": "HUMAN_REVIEW",
        "reason_codes": ["REFUND_OVER_LIMIT", "HIGH_RISK"],
        "summary": "Refunds above 200 need a person's approval.",
        "approval_id": "APR-000007",
    }


def test_the_approval_steps_show_the_hold_and_who_decided():
    timeline = build_timeline(ACTION, held_refund())

    assert timeline is not None
    held, decided = timeline.steps[6], timeline.steps[8]
    assert held.details["held"] is True
    assert held.details["approval_id"] == "APR-000007"
    assert decided.details["decision"] == "ALLOW"
    assert decided.details["checker"] == {
        "staff_id": "USRRAPP002",
        "decision": "approve",
    }


def test_the_outcome_leaves_out_what_the_event_does_not_hold():
    timeline = build_timeline(ACTION, held_refund())

    assert timeline is not None
    assert timeline.steps[-1].details == {
        "tool_name": "issue_refund",
        "status": "succeeded",
        "http_status": 200,
        "approval_id": "APR-000007",
        "outcome": "executed",
    }


def test_a_held_action_still_waiting_ends_held():
    timeline = build_timeline(ACTION, held_refund()[:4])

    assert timeline is not None
    assert timeline.outcome is TimelineOutcome.HELD
    assert timeline.decision == "HUMAN_REVIEW"


def test_a_blocked_action_ends_stopped_and_shows_its_incident():
    timeline = build_timeline(ACTION, blocked_and_incident())

    assert timeline is not None
    assert stages(timeline) == [
        "request",
        "tool_call",
        "data_origin",
        "policy",
        "decision",
        "outcome",
        "incident",
    ]
    assert timeline.outcome is TimelineOutcome.STOPPED
    assert timeline.execution_status is None
    assert timeline.steps[5].details == {
        "reason_codes": ["UNTRUSTED_ORIGIN"],
        "outcome": "stopped",
        "decision": "BLOCK",
    }
    incident = timeline.steps[6].details
    assert incident["change"] == "opened"
    assert incident["incident_id"] == "INC-000013"
    assert incident["severity"] == "high"


def test_a_kill_switch_action_tells_the_quarantine_and_its_incident():
    events = [
        Event(
            20,
            "agent_quarantined",
            {
                "agent_id": "AGT-001",
                "cause": "kill_switch",
                "reason": "Suspicious refunds reported by the fraud team.",
                "correlation_ids": [],
            },
            actor="USRASA001",
            decision="QUARANTINE",
        ),
        Event(
            21,
            "incident_opened",
            {
                "agent_id": "AGT-001",
                "kind": "quarantine",
                "severity": "critical",
                "summary": "Vera (AGT-001) quarantined by USRASA001 with the kill switch",
                "correlation_ids": [ACTION],
            },
            actor="USRASA001",
        ),
    ]

    timeline = build_timeline(ACTION, events)

    assert timeline is not None
    assert stages(timeline) == ["containment", "incident"]
    assert timeline.agent_id == "AGT-001"
    assert timeline.customer_id is None
    assert timeline.outcome is None
    assert timeline.steps[0].details["change"] == "quarantined"
    assert timeline.steps[0].actor == "USRASA001"
    assert timeline.steps[1].details["incident_id"] == "INC-000021"


def test_a_release_and_a_closed_incident_are_steps_too():
    events = [
        Event(
            30,
            "agent_released",
            {"agent_id": "AGT-001", "reason": "Checked with the fraud team."},
            actor="USRASA001",
        ),
        Event(
            31,
            "incident_closed",
            {
                "incident_id": "INC-000021",
                "agent_id": "AGT-001",
                "reason": "Checked with the fraud team.",
            },
            actor="USRASA001",
        ),
    ]

    timeline = build_timeline(ACTION, events)

    assert timeline is not None
    assert [step.details["change"] for step in timeline.steps] == [
        "released",
        "closed",
    ]


def test_a_malformed_request_still_gets_a_timeline():
    events = [
        Event(
            1,
            "action_received",
            {
                "authenticated_agent_id": None,
                "session": None,
                "session_error": "missing",
                "request": {"tool_name": 42, "arguments": "not an object"},
            },
        ),
        Event(2, "decision_made", "not an object", decision="BLOCK"),
        Event(3, "action_stopped", {"reason_codes": ["INVALID_ARGUMENTS"]}),
    ]

    timeline = build_timeline(ACTION, events)

    assert timeline is not None
    assert timeline.agent_id is None
    assert timeline.tool_name is None
    assert timeline.steps[0].details == {"session_error": "missing"}
    assert timeline.steps[1].details == {
        "tool_name": 42,
        "arguments": "not an object",
    }
    assert timeline.steps[2].details == {}
    assert stages(timeline) == [
        "request",
        "tool_call",
        "data_origin",
        "policy",
        "decision",
        "outcome",
    ]


@pytest.mark.parametrize("kind", list(AuditEventType))
def test_every_event_type_gives_at_least_one_step(kind):
    timeline = build_timeline(ACTION, [Event(1, kind.value, {})])

    assert timeline is not None
    assert len(timeline.steps) >= 1


def test_a_timeline_holds_at_most_max_steps():
    events = [Event(n, "incident_closed", {}) for n in range(1, MAX_STEPS + 6)]

    timeline = build_timeline(ACTION, events)

    assert timeline is not None
    assert len(timeline.steps) == MAX_STEPS


def test_the_timeline_round_trips_as_json():
    timeline = build_timeline(ACTION, held_refund())

    assert timeline is not None
    assert Timeline.model_validate_json(timeline.model_dump_json()) == timeline


def test_a_step_refuses_a_malformed_hash_or_event_id():
    step = {
        "sequence": 1,
        "stage": TimelineStage.REQUEST,
        "at": START,
        "actor": "sentinel-gateway",
        "correlation_id": ACTION,
        "event_id": "EVT-000001",
        "event_type": AuditEventType.ACTION_RECEIVED,
        "details": {},
    }
    TimelineStep(**step)
    with pytest.raises(ValidationError):
        TimelineStep(**{**step, "event_hash": "not-a-hash"})
    with pytest.raises(ValidationError):
        TimelineStep(**{**step, "event_id": "EVT-1"})
