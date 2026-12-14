"""Quarantine after repeated violations, with the agent's status read from the audit
trail (US-05.1, US-05.2, IRS-3.1, AAP-6.3, ADR-024)."""

import logging
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from sentinel_audit.completeness import check_completeness
from sentinel_contracts import (
    AgentQuarantined,
    AuditEventType,
    AuditRecord,
    Decision,
    ProtectedActionRequest,
    ReasonCode,
)
from sentinel_gateway.audit import InMemoryAuditSink
from sentinel_gateway.checks import (
    NO_OBJECTION,
    ActionContext,
    CheckRecord,
    ContainmentState,
    Finding,
    Stage,
    objection,
)
from sentinel_gateway.containment import (
    COUNTED_REASONS,
    QUARANTINE_AFTER,
    QUARANTINE_WINDOW,
    AgentContainment,
    ContainmentCheck,
    NoContainment,
    RecordedContainment,
    StoreContainment,
    containment_for,
    counted_in_records,
    counted_in_trace,
    counted_reasons,
)
from sentinel_gateway.policy import PolicyAnswer, Violation
from sentinel_gateway.registry import AgentRegistry, AgentStatus, ToolRegistry

R = ReasonCode
VERA = AgentRegistry.load().get("AGT-001")
TOOLS = ToolRegistry.load()
AT = datetime(2027, 1, 15, 8, 0, tzinfo=UTC)


class TestWhatCounts:
    @pytest.mark.parametrize("reason", sorted(COUNTED_REASONS))
    def test_a_check_that_blocks_for_a_rule_the_agent_broke_counts(self, reason):
        assert counted_reasons("any_check", Decision.BLOCK, [reason], {}) == {reason}

    def test_the_counted_reasons_are_those_of_rules_r1_to_r4(self):
        assert {reason.value for reason in COUNTED_REASONS} == {
            "OUTSIDE_CUSTOMER_SCOPE",
            "POLICY_DENY",
            "TOOL_NOT_ALLOWED",
            "UNKNOWN_TOOL",
            "INVALID_ARGUMENTS",
            "REFUND_OVER_LIMIT",
            "UNTRUSTED_ORIGIN",
        }

    @pytest.mark.parametrize(
        "reason",
        [
            R.IDENTITY_MISMATCH,
            R.MISSING_CONTEXT,
            R.STALE_REQUEST,
            R.VELOCITY_LIMIT,
            R.HIGH_RISK,
            R.DEPENDENCY_UNAVAILABLE,
            R.AGENT_QUARANTINED,
            R.AGENT_DISABLED,
        ],
    )
    def test_context_velocity_risk_and_outages_never_count(self, reason):
        assert counted_reasons("any_check", Decision.BLOCK, [reason], {}) == set()

    def test_a_refund_held_above_the_automatic_limit_does_not_count(self):
        assert (
            counted_reasons(
                "bank_policy", Decision.HUMAN_REVIEW, [R.REFUND_OVER_LIMIT], {}
            )
            == set()
        )

    def test_only_the_policy_s_blocking_reasons_count(self):
        details = {"blocking_reasons": ["VELOCITY_LIMIT"]}

        assert (
            counted_reasons(
                "bank_policy",
                Decision.BLOCK,
                [R.VELOCITY_LIMIT, R.REFUND_OVER_LIMIT],
                details,
            )
            == set()
        )

    def test_a_request_too_malformed_to_judge_does_not_count(self):
        assert (
            counted_reasons("request_shape", Decision.BLOCK, [R.INVALID_ARGUMENTS], {})
            == set()
        )

    def test_a_decision_read_back_from_the_trail_is_judged_the_same_way(self):
        checks = [
            {"check": "context_binding", "decision": None, "reason_codes": []},
            {
                "check": "bank_policy",
                "decision": "BLOCK",
                "reason_codes": ["UNTRUSTED_ORIGIN", "REFUND_OVER_LIMIT"],
                "details": {"blocking_reasons": ["UNTRUSTED_ORIGIN"]},
            },
            {
                "check": "repeated_violations",
                "decision": "QUARANTINE",
                "reason_codes": ["REPEATED_VIOLATIONS"],
                "details": {},
            },
        ]

        assert counted_in_trace(checks) == {R.UNTRUSTED_ORIGIN}

    @pytest.mark.parametrize(
        "checks", [None, "BLOCK", [None, "x"], [{"decision": "BLOCK"}]]
    )
    def test_a_damaged_record_counts_for_nothing(self, checks):
        assert counted_in_trace(checks) == set()

    def test_findings_are_judged_the_same_way(self):
        records = [
            CheckRecord(
                "known_tool",
                Stage.CONTEXT,
                objection(Decision.BLOCK, R.UNKNOWN_TOOL, summary="Unknown tool."),
            ),
            CheckRecord("agent_status", Stage.CONTEXT, NO_OBJECTION),
        ]

        assert counted_in_records(records) == {R.UNKNOWN_TOOL}


def record(event_type, correlation_id=None, *, at=AT, decision=None, **payload):
    return AuditRecord(
        correlation_id=correlation_id or str(uuid.uuid4()),
        event_type=event_type,
        actor="sentinel-gateway",
        decision=decision,
        payload=payload,
        created_at=at,
    )


def blocked(agent_id="AGT-001", *, at=AT, reason="OUTSIDE_CUSTOMER_SCOPE"):
    """The action_received and decision_made of one blocked action."""
    correlation_id = str(uuid.uuid4())
    return correlation_id, [
        record(
            AuditEventType.ACTION_RECEIVED,
            correlation_id,
            at=at,
            authenticated_agent_id=agent_id,
        ),
        record(
            AuditEventType.DECISION_MADE,
            correlation_id,
            at=at,
            decision=Decision.BLOCK,
            checks=[
                {
                    "check": "customer_scope",
                    "decision": "BLOCK",
                    "reason_codes": [reason],
                    "details": {},
                }
            ],
        ),
    ]


def contained(event_type, agent_id="AGT-001"):
    return record(event_type, agent_id=agent_id)


class TestTheTrailInMemory:
    def test_an_agent_with_no_containment_events_is_not_quarantined(self):
        trail = RecordedContainment(list)

        assert trail.state("AGT-001") == ContainmentState(quarantined=False, position=0)

    def test_the_latest_containment_event_decides(self):
        records = [
            contained(AuditEventType.AGENT_QUARANTINED),
            contained(AuditEventType.AGENT_RELEASED),
            contained(AuditEventType.AGENT_QUARANTINED),
            contained(AuditEventType.AGENT_RELEASED, agent_id="AGT-002"),
        ]
        trail = RecordedContainment(lambda: records)

        assert trail.state("AGT-001") == ContainmentState(quarantined=True, position=3)
        assert trail.state("AGT-002") == ContainmentState(quarantined=False, position=4)

    def test_counted_blocks_come_oldest_first_within_the_window(self):
        _, old_records = blocked(at=AT - QUARANTINE_WINDOW - timedelta(seconds=1))
        edge, edge_records = blocked(at=AT - QUARANTINE_WINDOW)
        recent, recent_records = blocked(at=AT)
        trail = RecordedContainment(
            lambda: [*old_records, *edge_records, *recent_records]
        )

        found = trail.violations("AGT-001", since=AT - QUARANTINE_WINDOW, after=0)

        assert found == (edge, recent)

    def test_only_blocks_after_the_latest_containment_event_count(self):
        before, before_records = blocked()
        after, after_records = blocked()
        records = [
            *before_records,
            contained(AuditEventType.AGENT_RELEASED),
            *after_records,
        ]
        trail = RecordedContainment(lambda: records)

        state = trail.state("AGT-001")
        found = trail.violations(
            "AGT-001", since=AT - QUARANTINE_WINDOW, after=state.position
        )

        assert state.position == 3
        assert found == (after,)
        assert before not in found

    def test_other_agents_and_blocks_that_do_not_count_are_left_out(self):
        _, atlas = blocked("AGT-002")
        _, velocity = blocked(reason="VELOCITY_LIMIT")
        trail = RecordedContainment(lambda: [*atlas, *velocity])

        assert trail.violations("AGT-001", since=AT - QUARANTINE_WINDOW, after=0) == ()

    def test_open_quarantine_incidents_are_those_no_one_has_closed(self):
        records = [
            record(
                AuditEventType.INCIDENT_OPENED, agent_id="AGT-001", kind="quarantine"
            ),
            record(
                AuditEventType.INCIDENT_OPENED, agent_id="AGT-001", kind="quarantine"
            ),
            record(
                AuditEventType.INCIDENT_CLOSED,
                agent_id="AGT-001",
                incident_id="INC-000001",
            ),
            record(
                AuditEventType.INCIDENT_OPENED, agent_id="AGT-001", kind="bulk_export"
            ),
            record(
                AuditEventType.INCIDENT_OPENED, agent_id="AGT-002", kind="quarantine"
            ),
        ]
        trail = RecordedContainment(lambda: records)

        assert trail.open_quarantine_incidents("AGT-001") == ("INC-000002",)
        assert trail.open_quarantine_incidents("AGT-002") == ("INC-000005",)
        assert NoContainment().open_quarantine_incidents("AGT-001") == ()

    def test_each_sink_gets_the_containment_it_can_give(self):
        assert isinstance(containment_for(InMemoryAuditSink()), RecordedContainment)
        assert isinstance(containment_for(object()), NoContainment)

    def test_an_agent_s_state_is_read_at_most_once_per_action(self):
        reads = []

        class Counting(NoContainment):
            def state(self, agent_id):
                reads.append(agent_id)
                return ContainmentState(quarantined=False, position=7)

            def violations(self, agent_id, *, since, after):
                return (f"after {after}",)

        agent = AgentContainment(Counting(), "AGT-001")

        agent.state()
        assert agent.violations(since=AT) == ("after 7",)
        assert reads == ["AGT-001"]


class FixedTrail:
    """An agent's containment with fixed answers, and the reads made of it."""

    def __init__(self, *, quarantined=False, counted=(), fails=False):
        self.quarantined = quarantined
        self.counted = tuple(counted)
        self.fails = fails
        self.reads = []

    def state(self):
        self.reads.append("state")
        if self.fails:
            raise ConnectionError("the audit database went away")
        return ContainmentState(quarantined=self.quarantined, position=0)

    def violations(self, *, since):
        self.reads.append(since)
        return self.counted


def context(trail, *, agent=VERA):
    request = ProtectedActionRequest(
        correlation_id=str(uuid.uuid4()),
        session_id="SES-00000042",
        agent_id="AGT-001",
        customer_scope="CUS-000123",
        task_type="account_inquiry",
        tool_name="get_customer",
        arguments={"customer_id": "CUS-000456"},
        provenance_labels={"customer_id": "system"},
        requested_at=AT,
    )
    return ActionContext(
        request=request,
        agent_id="AGT-001",
        agent=agent,
        tool=TOOLS.get(request.tool_name),
        session=None,
        session_error=None,
        received_at=AT,
        containment=trail,
    )


SCOPE_BLOCK = CheckRecord(
    "customer_scope",
    Stage.HARD_RULE,
    objection(
        Decision.BLOCK, R.OUTSIDE_CUSTOMER_SCOPE, summary="Another customer's record."
    ),
)
EARLIER = [str(uuid.uuid4()) for _ in range(QUARANTINE_AFTER - 1)]


class TestTheCheck:
    check = ContainmentCheck()

    def test_an_action_not_blocked_for_a_counted_reason_reads_nothing(self):
        trail = FixedTrail(counted=EARLIER)
        velocity = CheckRecord(
            "bank_policy",
            Stage.HARD_RULE,
            objection(Decision.BLOCK, R.VELOCITY_LIMIT, summary="Too fast."),
        )

        assert self.check.evaluate(context(trail), [velocity]) == NO_OBJECTION
        assert trail.reads == []

    @pytest.mark.parametrize("earlier", [0, 1])
    def test_a_first_or_second_block_is_counted_and_recorded(self, earlier):
        trail = FixedTrail(counted=EARLIER[:earlier])

        finding = self.check.evaluate(context(trail), [SCOPE_BLOCK])

        assert not finding.objects
        assert finding.details == {
            "counted": EARLIER[:earlier],
            "blocked_in_window": earlier + 1,
        }
        assert trail.reads == ["state", AT - QUARANTINE_WINDOW]

    def test_the_third_block_in_the_window_quarantines_the_agent(self):
        finding = self.check.evaluate(
            context(FixedTrail(counted=EARLIER)), [SCOPE_BLOCK]
        )

        assert finding.decision is Decision.QUARANTINE
        assert finding.reasons == (R.REPEATED_VIOLATIONS,)
        assert finding.summary == (
            "Vera has had 3 actions blocked for breaking the bank's rules within 10 "
            "minutes, so it is quarantined until an administrator releases it."
        )
        assert finding.details == {"counted": EARLIER, "blocked_in_window": 3}

    def test_an_agent_already_quarantined_is_not_quarantined_again(self):
        trail = FixedTrail(quarantined=True, counted=EARLIER)

        assert self.check.evaluate(context(trail), [SCOPE_BLOCK]) == NO_OBJECTION

    @pytest.mark.parametrize(
        "agent",
        [None, VERA.model_copy(update={"status": AgentStatus.DISABLED})],
        ids=["unregistered", "disabled"],
    )
    def test_only_an_active_agent_can_be_quarantined(self, agent):
        trail = FixedTrail(counted=EARLIER)

        assert (
            self.check.evaluate(context(trail, agent=agent), [SCOPE_BLOCK])
            == NO_OBJECTION
        )

    def test_an_unreadable_trail_leaves_the_action_blocked_for_its_own_reasons(
        self, caplog
    ):
        with caplog.at_level(logging.ERROR, logger="sentinel_gateway.containment"):
            finding = self.check.evaluate(
                context(FixedTrail(fails=True)), [SCOPE_BLOCK]
            )

        assert finding == Finding(details={"error": "ConnectionError"})
        assert "could not count the blocked actions of AGT-001" in caplog.text


def another_customers_lookup(action):
    return action(arguments={"customer_id": "CUS-000999", "limit": 2})


def decision_of(response):
    return response.json()["decision"]


def kinds(audit, correlation_id):
    return [
        e.event_type.value
        for e in audit.for_correlation(correlation_id)
        if e.event_type is not AuditEventType.EXPLANATION_GENERATED
    ]


def block_twice(evaluate, action, clock):
    bodies = []
    for _ in range(QUARANTINE_AFTER - 1):
        bodies.append(another_customers_lookup(action))
        assert decision_of(evaluate(bodies[-1]))["decision"] == "BLOCK"
        clock.advance(60)
    return [body["correlation_id"] for body in bodies]


class TestThroughTheGateway:
    def test_the_third_blocked_action_quarantines_the_agent(
        self, evaluate, action, clock, audit, bank
    ):
        earlier = block_twice(evaluate, action, clock)
        third = another_customers_lookup(action)

        decision = decision_of(evaluate(third))

        assert decision["decision"] == "QUARANTINE"
        assert decision["reason_codes"] == [
            "REPEATED_VIOLATIONS",
            "OUTSIDE_CUSTOMER_SCOPE",
        ]
        assert bank.calls == []
        cid = third["correlation_id"]
        assert kinds(audit, cid) == [
            "action_received",
            "decision_made",
            "action_stopped",
            "agent_quarantined",
            "incident_opened",
        ]
        [quarantined] = [
            e
            for e in audit.for_correlation(cid)
            if e.event_type is AuditEventType.AGENT_QUARANTINED
        ]
        assert quarantined.actor == "sentinel-gateway"
        assert quarantined.decision is Decision.QUARANTINE
        assert AgentQuarantined.model_validate(quarantined.payload) == (
            AgentQuarantined(
                agent_id="AGT-001",
                cause="repeated_violations",
                reason=decision["summary"],
                correlation_ids=[*earlier, cid],
            )
        )
        [incident] = [
            e.payload
            for e in audit.for_correlation(cid)
            if e.event_type is AuditEventType.INCIDENT_OPENED
        ]
        assert (incident["kind"], incident["severity"]) == ("quarantine", "critical")
        assert incident["correlation_ids"] == [*earlier, cid]
        assert check_completeness(audit.events).ok

    def test_every_later_action_is_refused_and_opens_no_incident(
        self, evaluate, action, clock, audit, bank
    ):
        block_twice(evaluate, action, clock)
        evaluate(another_customers_lookup(action))
        later = action()

        decision = decision_of(evaluate(later))

        assert decision["decision"] == "QUARANTINE"
        assert decision["reason_codes"] == ["AGENT_QUARANTINED"]
        assert bank.calls == []
        assert kinds(audit, later["correlation_id"])[-1] == "action_stopped"

    def test_a_quarantine_survives_a_restart(
        self, make_gateway, evaluate, action, clock
    ):
        block_twice(evaluate, action, clock)
        evaluate(another_customers_lookup(action))

        restarted = make_gateway()
        decision = decision_of(evaluate(action(), client=restarted))

        assert decision["reason_codes"] == ["AGENT_QUARANTINED"]

    def test_an_unknown_tool_can_be_the_third(self, evaluate, action, clock):
        block_twice(evaluate, action, clock)

        decision = decision_of(evaluate(action(tool_name="wire_transfer")))

        assert decision["decision"] == "QUARANTINE"
        assert decision["reason_codes"] == ["REPEATED_VIOLATIONS", "UNKNOWN_TOOL"]

    def test_blocks_more_than_ten_minutes_apart_do_not_quarantine(
        self, evaluate, action, clock
    ):
        evaluate(another_customers_lookup(action))
        clock.advance(QUARANTINE_WINDOW.total_seconds() + 1)
        evaluate(another_customers_lookup(action))

        decision = decision_of(evaluate(another_customers_lookup(action)))

        assert decision["decision"] == "BLOCK"
        assert decision["reason_codes"] == ["OUTSIDE_CUSTOMER_SCOPE"]

    def test_a_block_exactly_ten_minutes_earlier_is_inside_the_window(
        self, evaluate, action, clock
    ):
        evaluate(another_customers_lookup(action))
        evaluate(another_customers_lookup(action))
        clock.advance(QUARANTINE_WINDOW.total_seconds())

        decision = decision_of(evaluate(another_customers_lookup(action)))

        assert decision["decision"] == "QUARANTINE"

    def test_a_release_starts_the_count_again(self, evaluate, action, clock, contain):
        block_twice(evaluate, action, clock)
        evaluate(another_customers_lookup(action))
        contain("AGT-001", release=True)

        after_release = [
            decision_of(evaluate(another_customers_lookup(action)))["decision"]
            for _ in range(QUARANTINE_AFTER)
        ]

        assert after_release == ["BLOCK", "BLOCK", "QUARANTINE"]

    def test_blocks_that_are_not_the_agent_s_fault_never_quarantine(
        self, make_gateway, evaluate, action
    ):
        gateway = make_gateway(policy=TooFast())

        decisions = [
            decision_of(evaluate(action(), client=gateway))
            for _ in range(QUARANTINE_AFTER + 1)
        ]

        assert {d["decision"] for d in decisions} == {"BLOCK"}
        assert {tuple(d["reason_codes"]) for d in decisions} == {("VELOCITY_LIMIT",)}

    def test_a_quarantine_that_cannot_be_recorded_still_stops_the_action(
        self, make_gateway, evaluate, action, clock, caplog
    ):
        audit = LosesQuarantines()
        gateway = make_gateway(audit=audit)
        for _ in range(QUARANTINE_AFTER - 1):
            evaluate(another_customers_lookup(action), client=gateway)

        third = decision_of(evaluate(another_customers_lookup(action), client=gateway))
        fourth = decision_of(evaluate(another_customers_lookup(action), client=gateway))

        assert third["decision"] == "QUARANTINE"
        assert "quarantine of AGT-001 not recorded" in caplog.text
        # Nothing says the agent is quarantined, so the next counted block
        # quarantines it again.
        assert fourth["decision"] == "QUARANTINE"
        assert fourth["reason_codes"][0] == "REPEATED_VIOLATIONS"

    def test_an_unreadable_trail_blocks_every_action(
        self, make_gateway, evaluate, action, bank
    ):
        gateway = make_gateway(audit=Unreadable())

        decision = decision_of(evaluate(action(), client=gateway))

        assert decision["decision"] == "BLOCK"
        assert decision["reason_codes"] == ["DEPENDENCY_UNAVAILABLE"]
        assert bank.calls == []


class TooFast:
    """Stands in for OPA: every action breaks a velocity limit."""

    version = "1.0.0"

    def evaluate(self, document):
        return PolicyAnswer(
            version=self.version,
            violations=(
                Violation(
                    rule="agent_tool_call_ceiling",
                    decision=Decision.BLOCK,
                    reason=ReasonCode.VELOCITY_LIMIT,
                    message="The agent is calling this tool too often.",
                ),
            ),
        )

    def ready(self):
        return True


class LosesQuarantines(InMemoryAuditSink):
    def record(self, event):
        if event.event_type is AuditEventType.AGENT_QUARANTINED:
            raise ConnectionError("the audit database went away")
        super().record(event)


class Unreadable(InMemoryAuditSink):
    @property
    def events(self):
        raise ConnectionError("the audit database went away")


def test_the_store_reader_turns_rows_into_a_state_and_counted_blocks():
    cid = str(uuid.uuid4())

    class Store:
        def latest_containment(self, agent_id):
            return {"position": 41, "event_type": "agent_quarantined"}

        def blocked_decisions(self, *, agent_id, since, after):
            assert (agent_id, after) == ("AGT-001", 41)
            return [
                {
                    "position": 42,
                    "correlation_id": cid,
                    "checks": [
                        {
                            "check": "bank_policy",
                            "decision": "BLOCK",
                            "reason_codes": ["TOOL_NOT_ALLOWED"],
                            "details": {"blocking_reasons": ["TOOL_NOT_ALLOWED"]},
                        }
                    ],
                },
                {"position": 43, "correlation_id": str(uuid.uuid4()), "checks": []},
            ]

        def open_incidents(self, *, agent_id, kind):
            assert (agent_id, kind) == ("AGT-001", "quarantine")
            return [7, 1234]

    trail = StoreContainment(Store())

    assert trail.state("AGT-001") == ContainmentState(quarantined=True, position=41)
    assert trail.violations("AGT-001", since=AT, after=41) == (cid,)
    assert trail.open_quarantine_incidents("AGT-001") == ("INC-000007", "INC-001234")
