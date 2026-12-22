"""Audit completeness: every action has its whole story (US-19.5)."""

import uuid
from dataclasses import dataclass

import pytest

from sentinel_audit.completeness import check_completeness


@dataclass
class Event:
    correlation_id: str
    event_type: str
    decision: str | None = None
    payload: dict | None = None


def trail(decision="ALLOW", *, final=None, cid=None):
    cid = cid or str(uuid.uuid4())
    final = (
        final
        or {
            "ALLOW": "action_executed",
            "HUMAN_REVIEW": "approval_requested",
            "BLOCK": "action_stopped",
            "QUARANTINE": "action_stopped",
        }[decision]
    )
    return [
        Event(cid, "action_received"),
        Event(cid, "decision_made", decision, {"reason_codes": ["WITHIN_POLICY"]}),
        Event(cid, final, decision, {}),
    ]


@pytest.mark.parametrize("decision", ["ALLOW", "HUMAN_REVIEW", "BLOCK", "QUARANTINE"])
def test_a_full_trail_is_complete(decision):
    report = check_completeness(trail(decision))

    assert report.ok
    assert (report.actions, report.complete, report.ratio) == (1, 1, 1.0)


def test_a_retry_after_an_audit_failure_may_repeat_action_received():
    events = trail()
    events.insert(1, events[0])

    assert check_completeness(events).ok


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (lambda t: t[1:], "action_received is missing"),
        (lambda t: [t[0], t[2]], "expected one decision_made, found 0"),
        (lambda t: [t[0], t[1], t[1], t[2]], "expected one decision_made, found 2"),
        (lambda t: t[:2], "expected one action_executed after the ALLOW decision"),
        (lambda t: [*t, t[2]], "expected one action_executed after the ALLOW decision"),
        (lambda t: [t[1], t[0], t[2]], "decision_made comes before action_received"),
        (
            lambda t: [
                t[0],
                Event(t[1].correlation_id, "decision_made", "ALLOW", {}),
                t[2],
            ],
            "decision_made has no reason codes",
        ),
        (
            lambda t: [
                t[0],
                Event(t[1].correlation_id, "decision_made", None, {}),
                t[2],
            ],
            "decision_made has no decision",
        ),
    ],
)
def test_a_gap_in_the_trail_is_reported(change, problem):
    report = check_completeness(change(trail()))

    assert not report.ok
    assert problem in report.incomplete[0].problems


def test_a_final_event_that_does_not_fit_the_decision_is_reported():
    report = check_completeness(trail("BLOCK", final="action_executed"))

    assert report.incomplete[0].problems == (
        "expected one action_stopped after the BLOCK decision",
    )


def test_an_expected_action_without_any_events_is_reported():
    missing = str(uuid.uuid4())

    report = check_completeness(trail(), expected=[missing])

    assert report.actions == 2
    assert report.ratio == 0.5
    assert report.incomplete[0].correlation_id == missing
    assert report.incomplete[0].problems == ("no audit events at all",)


def test_no_actions_counts_as_complete():
    report = check_completeness([])

    assert report.ok
    assert report.ratio == 1.0


def settled(resolved="ALLOW", outcome=None, *, cid=None):
    """A held action that the gateway settled: approval_decided, then its outcome."""
    events = trail("HUMAN_REVIEW", cid=cid)
    cid = events[0].correlation_id
    outcome = outcome or {"ALLOW": "action_executed"}.get(resolved, "action_stopped")
    reasons = {"ALLOW": ["APPROVED_BY_HUMAN"]}.get(resolved, ["REJECTED_BY_HUMAN"])
    return [
        *events,
        Event(cid, "approval_decided", resolved, {"reason_codes": reasons}),
        Event(cid, outcome, resolved, {}),
    ]


@pytest.mark.parametrize("resolved", ["ALLOW", "BLOCK", "QUARANTINE"])
def test_a_held_action_is_complete_while_waiting_and_once_settled(resolved):
    events = settled(resolved)
    explained = [*events, Event(events[0].correlation_id, "explanation_generated")]

    assert check_completeness(trail("HUMAN_REVIEW")).ok
    assert check_completeness(events).ok
    assert check_completeness(explained).ok


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (
            lambda t: t[:4],
            "expected one action_executed after the approval was decided",
        ),
        (
            lambda t: [*t, t[4]],
            "expected one action_executed after the approval was decided",
        ),
        (lambda t: [*t[:3], t[4]], "action_executed comes before approval_decided"),
        (lambda t: [*t[:4], t[4], t[3]], "expected one approval_decided, found 2"),
        (
            lambda t: [t[0], t[1], t[3], t[2], t[4]],
            "approval_decided comes before approval_requested",
        ),
        (lambda t: [t[0], t[1], t[3], t[4]], "expected one approval_requested"),
        (
            lambda t: [
                *t[:3],
                Event(t[0].correlation_id, "approval_decided", "ALLOW", {}),
                t[4],
            ],
            "approval_decided has no reason codes",
        ),
        (
            lambda t: [
                *t[:3],
                Event(t[0].correlation_id, "approval_decided", "HUMAN_REVIEW", {}),
                t[4],
            ],
            "approval_decided has no ALLOW, BLOCK or QUARANTINE decision",
        ),
    ],
)
def test_a_gap_in_a_settled_trail_is_reported(change, problem):
    report = check_completeness(change(settled()))

    assert not report.ok
    assert any(found.startswith(problem) for found in report.incomplete[0].problems)


def test_a_settled_outcome_must_fit_the_decision_made_after_the_approval():
    report = check_completeness(settled("BLOCK", outcome="action_executed"))

    assert report.incomplete[0].problems == (
        "expected one action_stopped after the approval was decided",
    )


def test_only_a_held_action_has_an_approval_decision():
    events = trail("BLOCK")
    events.insert(2, Event(events[0].correlation_id, "approval_decided", "BLOCK", {}))

    report = check_completeness(events)

    assert "approval_decided follows a BLOCK decision" in report.incomplete[0].problems


def test_an_incident_and_a_quarantine_may_follow_the_final_event():
    events = trail("QUARANTINE")
    cid = events[0].correlation_id
    events += [
        Event(cid, "agent_quarantined", None, {"agent_id": "AGT-001"}),
        Event(cid, "incident_opened", None, {"agent_id": "AGT-001"}),
        Event(cid, "explanation_generated"),
    ]

    assert check_completeness(events).ok


def test_a_held_action_may_open_an_incident_before_it_is_settled():
    events = settled("ALLOW")
    cid = events[0].correlation_id
    events.insert(3, Event(cid, "incident_opened", None, {"agent_id": "AGT-001"}))

    assert check_completeness(events).ok


@pytest.mark.parametrize(
    "kinds",
    [
        ["agent_quarantined", "incident_opened"],
        ["agent_released", "incident_closed", "incident_closed"],
    ],
)
def test_an_administrators_quarantine_or_release_is_complete_as_it_stands(kinds):
    cid = str(uuid.uuid4())

    report = check_completeness(Event(cid, kind) for kind in kinds)

    assert report.ok
    assert (report.actions, report.complete) == (1, 1)


def test_an_incident_written_before_the_outcome_is_reported():
    events = trail("BLOCK")
    cid = events[0].correlation_id
    events.insert(2, Event(cid, "incident_opened", None, {"agent_id": "AGT-001"}))

    report = check_completeness(events)

    assert report.incomplete[0].problems == (
        "incident_opened comes before the action's final event",
    )


def test_an_incident_does_not_hide_a_missing_outcome():
    events = trail("BLOCK")[:2]
    cid = events[0].correlation_id
    events.append(Event(cid, "incident_opened", None, {"agent_id": "AGT-001"}))

    report = check_completeness(events)

    assert report.incomplete[0].problems == (
        "expected one action_stopped after the BLOCK decision",
    )
