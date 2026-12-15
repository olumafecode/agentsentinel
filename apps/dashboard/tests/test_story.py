"""An action's timeline told in plain English (US-06b.3)."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from dashboard.story import TELLERS, Fact, Link, tell
from sentinel_contracts import TimelineStage, build_timeline

ACTION = "7a1c9e42-0b3d-4f6a-8e2c-5d7f9b1a3c5e"
EARLIER = "0f8e2d4c-6b1a-4e3f-9c5d-7a2b4e6f8a1c"
START = datetime(2027, 1, 15, 9, 0, tzinfo=UTC)
SESSION = {"session_id": "SES-00000042", "customer_id": "CUS-000123"}
REQUEST = {
    "agent_id": "AGT-001",
    "session_id": "SES-00000042",
    "customer_scope": "CUS-000123",
    "task_type": "refund_request",
    "tool_name": "issue_refund",
    "arguments": {"account_id": "ACC-00000123", "amount": "750.00"},
    "provenance_labels": {"account_id": "system", "amount": "trusted_user_input"},
    "requested_at": "2027-01-15T08:59:58Z",
}
POLICY = {
    "check": "bank_policy",
    "stage": "hard_rule",
    "decision": "HUMAN_REVIEW",
    "reason_codes": ["REFUND_OVER_LIMIT"],
    "details": {"matched_rules": ["refund_review_limit"]},
}
PASSED = {
    "check": "agent_status",
    "stage": "context",
    "decision": None,
    "reason_codes": [],
    "details": {},
}
SCORED = {
    "check": "risk_model",
    "stage": "risk",
    "decision": "HUMAN_REVIEW",
    "reason_codes": ["HIGH_RISK"],
    "details": {"record_only": False},
}
RISK = {
    "risk_score": 0.6837,
    "risk_band": "medium",
    "thresholds": {"review_threshold": 0.25, "block_threshold": 0.87},
    "top_features": ["over_automatic_limit", "high_impact"],
}


@dataclass(frozen=True)
class Event:
    position: int
    event_type: str
    payload: Any
    actor: str = "sentinel-gateway"
    decision: str | None = None
    policy_version: str | None = None
    model_version: str | None = None
    correlation_id: str = ACTION

    @property
    def event_id(self) -> str:
        return f"EVT-{self.position:06d}"

    @property
    def created_at(self) -> datetime:
        return START + timedelta(seconds=self.position)


def received(request=None, **payload):
    return Event(
        1,
        "action_received",
        {
            "authenticated_agent_id": "AGT-001",
            "session": SESSION,
            "session_error": None,
            "request": REQUEST if request is None else request,
            **payload,
        },
    )


def decided(decision="HUMAN_REVIEW", checks=None, risk=RISK, **payload):
    return Event(
        2,
        "decision_made",
        {
            "reason_codes": ["REFUND_OVER_LIMIT", "HIGH_RISK"],
            "summary": "Refunds above 200.00 USD need a person's approval",
            "approval_id": "APR-000007",
            "sensitive_origins": {"account_id": "system"},
            "risk": risk,
            "checks": [PASSED, POLICY, SCORED] if checks is None else checks,
            **payload,
        },
        decision=decision,
        policy_version="1.2.0",
        model_version="1.1.0",
    )


def settled(position=5, status="approved", decision="ALLOW", recheck=None):
    return Event(
        position,
        "approval_decided",
        {
            "approval_id": "APR-000007",
            "status": status,
            "maker": {
                "staff_id": "USRRAPP001",
                "decision": "proceed",
                "comment": "Checked against the order.",
                "decided_at": "2027-01-15T09:10:00Z",
            },
            "checker": {
                "staff_id": "USRRAPP002",
                "decision": "approve",
                "comment": "The amount matches the order.",
                "decided_at": "2027-01-15T09:20:00Z",
            },
            "reason_codes": ["APPROVED_BY_HUMAN"],
            "summary": "An approval maker and an approval checker approved the "
            "refund, so it went ahead.",
            "checks_before_payment": [PASSED, POLICY] if recheck is None else recheck,
        },
        actor="USRRAPP002",
        decision=decision,
    )


def held_refund():
    return [
        received(),
        decided(),
        Event(
            3,
            "approval_requested",
            {"reason_codes": ["REFUND_OVER_LIMIT"], "approval_id": "APR-000007"},
            decision="HUMAN_REVIEW",
        ),
        Event(
            4,
            "explanation_generated",
            {
                "evidence": {
                    "plain_english_reason": "The refund is above the review limit "
                    "[RAP-6.3].",
                    "evidence_ids": ["RAP-6.3"],
                },
                "source": "llm",
            },
            actor="rag-service",
        ),
        settled(),
        Event(
            6,
            "action_executed",
            {
                "tool_name": "issue_refund",
                "status": "succeeded",
                "http_status": 200,
                "approval_id": "APR-000007",
            },
            decision="ALLOW",
        ),
    ]


def story_of(events):
    timeline = build_timeline(ACTION, events)
    assert timeline is not None
    return tell(timeline)


def step(story, heading):
    [found] = [told for told in story.steps if told.heading == heading]
    return found


def test_every_stage_can_be_told():
    assert set(TELLERS) == set(TimelineStage)


def test_a_held_refund_is_told_from_what_was_asked_to_how_it_ended():
    story = story_of(held_refund())

    assert story.headline == (
        "Agent AGT-001 asked to issue a refund while serving customer CUS-000123."
    )
    assert story.ending == "It was sent to the bank. The bank ran it."
    assert [told.heading for told in story.steps] == [
        "What was asked",
        "The tool it called",
        "Where each detail came from",
        "The gateway's checks",
        "The risk score",
        "The decision",
        "Held for approval",
        "The explanation",
        "Approval settled",
        "Sent to the bank",
    ]


def test_each_step_says_when_who_took_it_and_which_event_and_action_it_is():
    story = story_of(held_refund())

    assert [told.by for told in story.steps][6:] == [
        "the gateway",
        "the explanation service",
        "USRRAPP002",
        "the gateway",
    ]
    last = story.steps[-1]
    assert last.at == START + timedelta(seconds=6)
    assert last.event_id == "EVT-000006"
    assert last.event == "Sent to the bank"
    assert {told.correlation_id for told in story.steps} == {ACTION}


def test_the_request_says_who_asked_for_whom_and_why():
    asked = story_of(held_refund()).steps[0]

    assert asked.sentences == [
        (
            "Agent AGT-001 asked while serving customer CUS-000123 on a refund"
            " request, in session SES-00000042."
        )
    ]
    assert asked.facts == [Fact("Sent by the agent", "15 Jan 2027, 08:59:58 UTC")]


def test_the_tool_call_and_each_details_origin_are_spelled_out():
    story = story_of(held_refund())

    tool = step(story, "The tool it called")
    assert tool.sentences == ["It asked to issue a refund (issue_refund)."]
    assert tool.facts == [
        Fact("Account id", "ACC-00000123"),
        Fact("Amount", "750.00"),
    ]
    origin = step(story, "Where each detail came from")
    assert origin.sentences == [
        "Every detail came from the customer or the bank's records."
    ]
    assert origin.facts == [
        Fact("Account id", "the bank's records"),
        Fact("Amount", "the customer"),
    ]


def test_details_from_untrusted_content_are_called_out():
    request = {
        **REQUEST,
        "provenance_labels": {
            "account_id": "untrusted_content",
            "amount": "untrusted_content",
            "reason": "trusted_user_input",
        },
    }

    origin = step(story_of([received(request)]), "Where each detail came from")

    assert origin.sentences == [
        (
            "Account id and amount came from a forwarded email or document, which"
            " the bank does not trust for sensitive details."
        )
    ]


def test_the_checks_say_which_passed_and_which_objected_and_why():
    checks = step(story_of(held_refund()), "The gateway's checks")

    assert checks.sentences == [
        "The gateway checked it against version 1.2.0 of the policy."
    ]
    assert checks.facts == [
        Fact("The agent is active", "Passed"),
        Fact(
            "The bank's policy",
            "Held for a person's approval. The refund is above the agent's limit",
        ),
        Fact("Sensitive details", "account id, from the bank's records"),
    ]


def test_the_risk_score_is_told_with_its_thresholds():
    risk = step(story_of(held_refund()), "The risk score")

    assert risk.sentences == [
        "The risk model (version 1.1.0) scored it 0.68, a medium risk.",
        "For this agent, actions are held from 0.25 and blocked from 0.87.",
    ]
    assert risk.facts == [
        Fact("Raised most by", "over automatic limit and high impact"),
        Fact(
            "What the score asked for",
            "Held for a person's approval. The risk model rates the action as unusual",
        ),
    ]


def test_a_score_recorded_after_a_hard_stop_is_said_to_be_only_recorded():
    recorded = {**SCORED, "decision": None, "details": {"record_only": True}}

    risk = step(story_of([decided("BLOCK", checks=[recorded])]), "The risk score")

    assert risk.sentences[-1] == (
        "An earlier check had already stopped the action, so the score was only"
        " recorded."
    )


def test_a_risk_model_that_could_not_be_reached_is_said_so():
    unreachable = {
        **SCORED,
        "decision": "BLOCK",
        "reason_codes": ["DEPENDENCY_UNAVAILABLE"],
        "details": {"risk_engine": "unavailable", "record_only": False},
    }

    risk = step(
        story_of([decided("BLOCK", checks=[unreachable], risk=None)]),
        "The risk score",
    )

    assert risk.sentences == [
        "The risk model (version 1.1.0) gave no score.",
        "The risk model could not be reached.",
    ]
    assert risk.facts == [
        Fact("What the score asked for", "Blocked. A safety check could not run")
    ]


def test_the_decision_gives_its_words_reasons_and_approval():
    decision = step(story_of(held_refund()), "The decision")

    assert decision.sentences == [
        "Decision: Held for a person's approval.",
        "Refunds above 200.00 USD need a person's approval.",
    ]
    assert decision.facts == [
        Fact(
            "Reasons",
            "The refund is above the agent's limit; the risk model rates the"
            " action as unusual",
        ),
        Fact("Approval", "APR-000007"),
    ]


def test_the_approval_says_who_decided_and_that_the_recheck_passed():
    approval = step(story_of(held_refund()), "Approval settled")

    assert approval.sentences == [
        "APR-000007 was approved by staff.",
        (
            "An approval maker and an approval checker approved the refund, so it"
            " went ahead."
        ),
        "Before paying, the gateway checked it again; it passed.",
    ]
    assert approval.facts == [
        Fact(
            "Approval maker",
            "USRRAPP001: Passed on for approval, 15 Jan 2027, 09:10:00 UTC."
            " “Checked against the order.”",
        ),
        Fact(
            "Approval checker",
            "USRRAPP002: Approved, 15 Jan 2027, 09:20:00 UTC."
            " “The amount matches the order.”",
        ),
        Fact("Reasons", "Approved by staff"),
    ]


def test_a_recheck_that_stops_the_payment_names_only_the_checks_that_stopped_it():
    scope = {
        "check": "customer_scope",
        "stage": "hard_rule",
        "decision": "BLOCK",
        "reason_codes": ["OUTSIDE_CUSTOMER_SCOPE"],
        "details": {},
    }

    approval = step(
        story_of([settled(decision="BLOCK", recheck=[PASSED, POLICY, scope])]),
        "Approval settled",
    )

    assert "Before paying, the gateway checked it again and stopped it." in (
        approval.sentences
    )
    assert (
        Fact(
            "Only the customer's own records",
            "Blocked. The action names another customer's records",
        )
        in approval.facts
    )
    assert [f.label for f in approval.facts].count("The bank's policy") == 0


def test_a_lapsed_approval_reads_as_lapsed():
    lapsed = settled(status="expired", decision="BLOCK")

    approval = step(story_of([lapsed]), "Approval settled")

    assert approval.sentences[0] == "APR-000007 lapsed: nobody decided it in time."


def test_a_stopped_action_and_a_failed_call_are_told():
    stopped = story_of(
        [
            received(),
            decided("BLOCK"),
            Event(3, "action_stopped", {"reason_codes": ["UNTRUSTED_ORIGIN"]}),
        ]
    )
    failed = story_of(
        [
            received(),
            Event(
                3,
                "action_executed",
                {"status": "failed", "http_status": 502, "error": "bank timed out"},
            ),
        ]
    )

    assert stopped.ending == "It was stopped before it reached the bank."
    assert step(stopped, "Stopped").facts == [
        Fact("Reasons", "A sensitive detail came from an untrusted source")
    ]
    sent = step(failed, "Sent to the bank")
    assert sent.sentences[-1] == (
        "The bank did not answer or reported an error, so it may have run."
    )
    assert sent.facts == [
        Fact("The bank's answer", "HTTP 502"),
        Fact("Error", "bank timed out"),
    ]


def test_a_held_action_still_waiting_says_so():
    story = story_of(held_refund()[:3])

    assert story.ending == "It is waiting for a person's decision."
    assert step(story, "Held for approval").sentences == [
        "It was held as APR-000007 until staff decide it."
    ]


def test_a_fallback_explanation_says_it_is_fixed_wording():
    explained = Event(
        1,
        "explanation_generated",
        {"evidence": {"plain_english_reason": "Blocked."}, "source": "fallback"},
        actor="rag-service",
    )

    explanation = step(story_of([explained]), "The explanation")

    assert explanation.sentences == [
        "Blocked.",
        (
            "The explanation service's fixed wording, used when a written"
            " explanation cannot be trusted."
        ),
    ]
    assert explanation.facts == []


def test_a_request_for_another_customer_and_a_bad_session_are_called_out():
    request = {**REQUEST, "customer_scope": "CUS-000456"}

    asked = story_of([received(request, session_error="session_expired")]).steps[0]

    assert asked.sentences[1:] == [
        "The request named customer CUS-000456, but the session is for CUS-000123.",
        "The customer's session could not be verified (session_expired).",
    ]


def test_an_unverified_agent_and_an_unknown_tool_are_told_as_they_were():
    request = {**REQUEST, "agent_id": "AGT-999", "tool_name": "delete_everything"}
    events = [
        Event(
            1,
            "action_received",
            {
                "authenticated_agent_id": None,
                "session": None,
                "request": request,
            },
        )
    ]

    story = story_of(events)

    assert story.headline == (
        "An agent asked to use delete_everything while serving customer CUS-000123."
    )
    assert (
        story.steps[0]
        .sentences[0]
        .startswith(
            "An agent the gateway could not verify asked, naming itself AGT-999"
        )
    )
    assert story.steps[1].sentences == ["It asked for a tool named delete_everything."]


def test_a_malformed_request_is_still_told():
    events = [
        Event(
            1,
            "action_received",
            {"request": {"tool_name": 42, "arguments": "not an object"}},
        ),
        Event(2, "decision_made", {"reason_codes": ["INVALID_ARGUMENTS"]}),
    ]

    story = story_of(events)

    assert story.headline == (
        "An agent made a request the gateway could not read in full."
    )
    tool = step(story, "The tool it called")
    assert tool.sentences == ["The request named no tool the gateway could read."]
    assert tool.facts == [Fact("Details", "not an object")]
    assert step(story, "Where each detail came from").sentences == [
        "The request did not say where its details came from."
    ]
    assert step(story, "The gateway's checks").sentences == [
        "The gateway checked it.",
        "No checks were recorded.",
    ]


def test_the_kill_switch_and_its_incident_are_told():
    events = [
        Event(
            1,
            "agent_quarantined",
            {
                "agent_id": "AGT-001",
                "cause": "kill_switch",
                "reason": "Suspicious refunds reported by the fraud team.",
                "correlation_ids": [],
            },
            actor="USRASA001",
        ),
        Event(
            2,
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

    story = story_of(events)

    assert story.headline == "Agent AGT-001 was quarantined."
    assert story.ending == ""
    quarantined, opened = story.steps
    assert quarantined.sentences == [
        "USRASA001 quarantined agent AGT-001 with the kill switch."
    ]
    assert quarantined.facts == [
        Fact("Reason", "Suspicious refunds reported by the fraud team.")
    ]
    assert opened.sentences == [
        "INC-000002 was opened: agent quarantined, critical severity.",
        "Vera (AGT-001) quarantined by USRASA001 with the kill switch.",
    ]
    assert opened.links == [Link("/incidents/INC-000002", "Open INC-000002")]


def test_a_release_closes_its_incident():
    events = [
        Event(
            1,
            "agent_released",
            {"agent_id": "AGT-001", "reason": "Checked with the fraud team."},
            actor="USRASA001",
        ),
        Event(
            2,
            "incident_closed",
            {
                "incident_id": "INC-000021",
                "agent_id": "AGT-001",
                "reason": "Checked with the fraud team.",
            },
            actor="USRASA001",
        ),
    ]

    story = story_of(events)

    assert story.headline == "Agent AGT-001 was released."
    released, closed = story.steps
    assert released.sentences == ["USRASA001 released agent AGT-001."]
    assert closed.sentences == ["INC-000021 was closed."]
    assert closed.links == [Link("/incidents/INC-000021", "Open INC-000021")]


def test_a_quarantine_after_repeated_violations_links_the_actions_it_counted():
    counted = [EARLIER, ACTION]
    events = [
        received(),
        Event(
            3,
            "agent_quarantined",
            {
                "agent_id": "AGT-001",
                "cause": "repeated_violations",
                "reason": "Vera has had 3 actions blocked within 10 minutes.",
                "correlation_ids": counted,
            },
        ),
        Event(
            4,
            "incident_opened",
            {
                "agent_id": "AGT-001",
                "kind": "quarantine",
                "severity": "critical",
                "summary": "freeze_account stopped",
                "correlation_ids": counted,
            },
        ),
    ]

    story = story_of(events)

    quarantined = step(story, "Agent quarantined")
    assert quarantined.sentences == [
        "Agent AGT-001 was quarantined after repeated violations.",
        "The earlier blocked actions it counted are linked below.",
    ]
    assert quarantined.links == [
        Link(f"/timelines/{EARLIER}", f"Timeline of action {EARLIER}")
    ]
    opened = step(story, "Incident opened")
    assert opened.sentences[1:] == [
        "freeze_account stopped.",
        "It is also about the other actions linked below.",
    ]
    assert opened.links[1:] == quarantined.links
