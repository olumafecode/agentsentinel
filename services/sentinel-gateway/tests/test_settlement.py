"""Held actions are paid or stopped once staff have settled them, at most once
(US-03.3, FR-11, ADR-021)."""

import threading
from datetime import UTC, datetime, timedelta

import pytest

from sentinel_audit.completeness import check_completeness
from sentinel_contracts import (
    ApprovalOutcome,
    ApprovalRequest,
    ApprovalStatus,
    AuditEventType,
    Decision,
    ReasonCode,
    SettledApproval,
)
from sentinel_gateway.approvals import ApprovalsUnavailable
from sentinel_gateway.audit import InMemoryAuditSink
from sentinel_gateway.policy import PolicyAnswer, PolicyUnavailable, Violation
from sentinel_gateway.settlement import RecordedTrail, SettlementWorker

MAKER, CHECKER = "USRRAPP001", "USRRAPP002"
HOLD = Violation(
    rule="refund_above_automatic_limit",
    decision=Decision.HUMAN_REVIEW,
    reason=ReasonCode.REFUND_OVER_LIMIT,
    message="Refunds above 200.00 USD need a person's approval.",
)
NEVER = Violation(
    rule="refund_above_hard_cap",
    decision=Decision.BLOCK,
    reason=ReasonCode.REFUND_OVER_LIMIT,
    message="Refunds above 5000.00 USD are never allowed.",
)
SPEEDING = Violation(
    rule="customer_daily_refund_total",
    decision=Decision.HUMAN_REVIEW,
    reason=ReasonCode.VELOCITY_LIMIT,
    message="This refund would take the customer's refunds without approval above "
    "1000.00 USD within 24 hours, so a person must approve it.",
)


class RefundPolicy:
    """Stands in for OPA: every refund needs a person's approval. Set ``block`` to
    make the policy refuse refunds outright, as if the bank had changed its rules,
    ``hold`` to hold refunds for another rule, and ``down`` to make OPA unreachable."""

    version = "1.0.0"

    def __init__(self) -> None:
        self.block = False
        self.hold = HOLD
        self.down = False
        self.inputs = []

    def evaluate(self, document):
        self.inputs.append(document)
        if self.down:
            raise PolicyUnavailable("OPA could not be reached")
        if document["action"]["tool_name"] != "issue_refund":
            return PolicyAnswer(version=self.version, violations=())
        found = (self.hold, NEVER) if self.block else (self.hold,)
        return PolicyAnswer(version=self.version, violations=found)

    def ready(self):
        return True


class Desk:
    """Stands in for the approval service: holds actions and lets a test settle them."""

    def __init__(self, clock) -> None:
        self._clock = clock
        self.held = {}
        self.closures = {}
        self.unavailable = False
        self.closing_fails = 0

    def request_approval(self, request, verdict):
        approval_id = f"APR-{len(self.held) + 1:06d}"
        created = self._now()
        refund = request.tool_name == "issue_refund"
        approval = ApprovalRequest(
            approval_id=approval_id,
            correlation_id=request.correlation_id,
            requested_by=request.agent_id,
            customer_id=request.customer_scope,
            tool_name=request.tool_name,
            kind="refund" if refund else "other",
            reason=verdict.summary,
            status="pending_review" if refund else "pending_approval",
            created_at=created,
            expires_at=created + timedelta(hours=1),
        )
        self.held[approval_id] = (approval, request, list(verdict.reasons))
        return approval_id

    def decide(self, approval_id, status, *, maker="proceed", checker="approve"):
        approval, request, reasons = self.held[approval_id]
        steps = {}
        if maker:
            steps |= {
                "maker_id": MAKER,
                "maker_decision": maker,
                "maker_comment": "The order was never delivered.",
                "made_at": approval.created_at + timedelta(minutes=1),
            }
        if checker:
            steps |= {
                "checker_id": CHECKER,
                "checker_decision": checker,
                "checker_comment": "The amount matches the purchase.",
                "checked_at": approval.created_at + timedelta(minutes=2),
            }
        settled = ApprovalRequest.model_validate(
            {**approval.model_dump(), "status": status, **steps}
        )
        self.held[approval_id] = (settled, request, reasons)

    def settled(self, limit=50):
        if self.unavailable:
            raise ApprovalsUnavailable("the approval service could not be reached")
        return [
            SettledApproval(approval=approval, request=request, reason_codes=reasons)
            for approval_id, (approval, request, reasons) in self.held.items()
            if not approval.status.open and approval_id not in self.closures
        ][:limit]

    def close_request(self, approval_id, closure):
        if self.closing_fails:
            self.closing_fails -= 1
            raise ApprovalsUnavailable("the approval service could not be reached")
        self.closures[approval_id] = closure
        return self.held[approval_id][0]

    def ready(self):
        return True

    def _now(self):
        return datetime.fromtimestamp(self._clock(), tz=UTC)


@pytest.fixture
def policy():
    return RefundPolicy()


@pytest.fixture
def desk(clock):
    return Desk(clock)


@pytest.fixture
def held(make_gateway, evaluate, refund, refund_session, desk):
    """A gateway with the desk, and the refund of the 750.00 order TXN-0000004567,
    which it has held as APR-000001."""
    gateway = make_gateway(approvals=desk)
    body = large_refund(refund)

    outcome = evaluate(body, session=refund_session, client=gateway).json()

    assert outcome["decision"]["decision"] == "HUMAN_REVIEW"
    assert outcome["decision"]["approval_id"] == "APR-000001"
    gateway.settlement = gateway.app.state.settlement
    gateway.correlation_id = body["correlation_id"]
    return gateway


def large_refund(refund, amount="750.00"):
    arguments = {
        **refund()["arguments"],
        "amount": amount,
        "original_transaction_id": "TXN-0000004567",
    }
    return refund(arguments=arguments)


def kinds(audit, correlation_id):
    """The action's event types, without the explanations written alongside."""
    return [
        event.event_type.value
        for event in audit.for_correlation(correlation_id)
        if event.event_type is not AuditEventType.EXPLANATION_GENERATED
    ]


def settled_events(audit, correlation_id):
    events = audit.for_correlation(correlation_id)
    decided = next(e for e in events if e.event_type is AuditEventType.APPROVAL_DECIDED)
    return decided, events[events.index(decided) + 1]


def tool_calls(bank):
    return [r.url.path for r in bank.calls]


def test_an_approved_refund_is_paid_once_under_its_correlation_id(
    held, desk, bank, audit, refunds_for, explainer
):
    desk.decide("APR-000001", "approved")

    assert held.settlement.run_once() == 1
    assert held.settlement.run_once() == 0

    assert tool_calls(bank) == ["/v1/tools/issue_refund"]
    assert len(refunds_for("TXN-0000004567")) == 1
    decided, executed = settled_events(audit, held.correlation_id)
    assert decided.actor == CHECKER
    assert decided.decision is Decision.ALLOW
    assert decided.policy_version == "1.0.0"
    assert decided.payload["reason_codes"] == ["APPROVED_BY_HUMAN"]
    assert decided.payload["status"] == "approved"
    assert decided.payload["maker"]["staff_id"] == MAKER
    assert decided.payload["checker"]["comment"] == "The amount matches the purchase."
    assert executed.event_type is AuditEventType.ACTION_EXECUTED
    assert executed.payload["status"] == "succeeded"
    assert executed.payload["approval_id"] == "APR-000001"
    closure = desk.closures["APR-000001"]
    assert closure.outcome is ApprovalOutcome.EXECUTED
    assert closure.reason_codes == [ReasonCode.APPROVED_BY_HUMAN]
    assert explainer.requests[-1].reason_codes == [ReasonCode.APPROVED_BY_HUMAN]
    assert check_completeness(audit.events).ok


def test_the_check_before_payment_ignores_the_session_age_and_recent_activity(
    held, desk, bank, policy, clock
):
    clock.now += 6 * 3600
    desk.decide("APR-000001", "approved")

    held.settlement.run_once()

    assert tool_calls(bank) == ["/v1/tools/issue_refund"]
    assert policy.inputs[-1]["activity"] == {"recent": [], "agent_last_minute": {}}


def test_an_approval_does_not_override_a_rule_that_now_blocks_the_refund(
    held, desk, bank, audit, policy
):
    desk.decide("APR-000001", "approved")
    policy.block = True

    held.settlement.run_once()

    assert tool_calls(bank) == []
    decided, stopped = settled_events(audit, held.correlation_id)
    assert decided.decision is Decision.BLOCK
    assert decided.actor == CHECKER
    assert decided.payload["status"] == "approved"
    assert decided.payload["summary"] == NEVER.message
    assert [c["check"] for c in decided.payload["checks_before_payment"]] == [
        "agent_status",
        "known_tool",
        "bank_policy",
        "customer_scope",
    ]
    assert stopped.event_type is AuditEventType.ACTION_STOPPED
    assert stopped.payload["reason_codes"] == ["REFUND_OVER_LIMIT"]
    assert desk.closures["APR-000001"].outcome is ApprovalOutcome.STOPPED
    assert check_completeness(audit.events).ok


def test_an_approved_refund_of_an_agent_quarantined_since_is_never_paid(
    held, desk, bank, audit, contain
):
    desk.decide("APR-000001", "approved")
    contain("AGT-001")

    held.settlement.run_once()

    assert tool_calls(bank) == []
    decided, stopped = settled_events(audit, held.correlation_id)
    assert decided.decision is Decision.QUARANTINE
    assert decided.payload["reason_codes"] == ["AGENT_QUARANTINED"]
    assert stopped.event_type is AuditEventType.ACTION_STOPPED
    assert desk.closures["APR-000001"].outcome is ApprovalOutcome.STOPPED
    assert "incident_opened" not in kinds(audit, held.correlation_id)
    assert check_completeness(audit.events).ok


@pytest.mark.parametrize(
    ("status", "steps", "actor", "reason", "summary"),
    [
        (
            "rejected",
            {"checker": "reject"},
            CHECKER,
            "REJECTED_BY_HUMAN",
            "An approval checker rejected the refund, so it did not go ahead.",
        ),
        (
            "rejected",
            {"maker": "decline", "checker": None},
            MAKER,
            "REJECTED_BY_HUMAN",
            "An approval maker declined the refund, so it did not go ahead.",
        ),
        (
            "expired",
            {"maker": None, "checker": None},
            "approval-service",
            "APPROVAL_EXPIRED",
            "Nobody decided the held refund before it lapsed, so it did not go ahead.",
        ),
    ],
)
def test_a_rejected_or_lapsed_refund_is_stopped_and_never_reaches_the_bank(
    held, desk, bank, audit, status, steps, actor, reason, summary
):
    desk.decide("APR-000001", status, **steps)

    assert held.settlement.run_once() == 1

    assert tool_calls(bank) == []
    decided, stopped = settled_events(audit, held.correlation_id)
    assert (decided.actor, decided.decision) == (actor, Decision.BLOCK)
    assert decided.payload["summary"] == summary
    assert stopped.event_type is AuditEventType.ACTION_STOPPED
    assert stopped.payload == {"reason_codes": [reason], "approval_id": "APR-000001"}
    closure = desk.closures["APR-000001"]
    assert (closure.outcome, closure.reason_codes) == (
        ApprovalOutcome.STOPPED,
        [reason],
    )
    assert check_completeness(audit.events).ok


def test_a_closure_that_does_not_arrive_is_sent_again_without_paying_again(
    held, desk, bank, audit
):
    desk.decide("APR-000001", "approved")
    desk.closing_fails = 1

    assert held.settlement.run_once() == 0
    assert held.settlement.run_once() == 1

    assert tool_calls(bank) == ["/v1/tools/issue_refund"]
    assert kinds(audit, held.correlation_id).count("action_executed") == 1
    assert desk.closures["APR-000001"].outcome is ApprovalOutcome.EXECUTED


class LosesExecutedEvents(InMemoryAuditSink):
    """Fails to write action_executed, as if the gateway stopped right after paying."""

    def record(self, event):
        if event.event_type is AuditEventType.ACTION_EXECUTED and not getattr(
            self, "recovered", False
        ):
            raise ConnectionError("the gateway stopped")
        super().record(event)


def test_a_round_cut_short_after_paying_is_finished_without_paying_twice(
    make_gateway, evaluate, refund, refund_session, desk, bank, refunds_for
):
    audit = LosesExecutedEvents()
    gateway = make_gateway(approvals=desk, audit=audit)
    body = large_refund(refund)
    evaluate(body, session=refund_session, client=gateway)
    desk.decide("APR-000001", "approved")
    desk.closing_fails = 1
    settlement = gateway.app.state.settlement

    settlement.run_once()
    audit.recovered = True
    settlement.run_once()

    assert len(refunds_for("TXN-0000004567")) == 1
    events = audit.for_correlation(body["correlation_id"])
    executed = [e for e in events if e.event_type is AuditEventType.ACTION_EXECUTED][-1]
    assert executed.event_type is AuditEventType.ACTION_EXECUTED
    assert executed.payload["status"] == "failed"
    assert executed.payload["error"]["code"] == "gateway_interrupted"
    assert desk.closures["APR-000001"].outcome is ApprovalOutcome.EXECUTED
    assert check_completeness(audit.events).ok


def test_a_stop_cut_short_is_finished_with_the_reasons_it_recorded(
    held, desk, audit, bank
):
    desk.decide("APR-000001", "rejected", checker="reject")
    settlement = held.settlement
    original = settlement._final
    settlement._final = lambda *args: None
    desk.closing_fails = 1

    settlement.run_once()
    settlement._final = original
    settlement.run_once()

    assert kinds(audit, held.correlation_id)[-2:] == [
        "approval_decided",
        "action_stopped",
    ]
    assert audit.events[-1].payload["reason_codes"] == ["REJECTED_BY_HUMAN"]
    assert desk.closures["APR-000001"].reason_codes == [ReasonCode.REJECTED_BY_HUMAN]
    assert tool_calls(bank) == []


def test_an_action_another_gateway_is_settling_is_left_alone(held, desk, bank, audit):
    desk.decide("APR-000001", "approved")
    trail = held.settlement._trail

    with trail.exclusive(f"settle:{held.correlation_id}") as mine:
        assert mine
        assert held.settlement.run_once() == 0

    assert tool_calls(bank) == []
    assert "approval_decided" not in kinds(audit, held.correlation_id)
    assert held.settlement.run_once() == 1


def test_nothing_is_settled_while_the_approval_service_is_down(held, desk, bank):
    desk.decide("APR-000001", "approved")
    desk.unavailable = True

    assert held.settlement.run_once() == 0
    assert tool_calls(bank) == []


def test_one_action_that_cannot_be_settled_does_not_hold_up_the_others(
    held, desk, evaluate, refund, refund_session, bank
):
    second = large_refund(refund, amount="300.00")
    evaluate(second, session=refund_session, client=held)
    desk.decide("APR-000001", "approved")
    desk.decide("APR-000002", "rejected", checker="reject")
    calls = []
    settle = held.settlement._settle

    def first_fails(item):
        calls.append(item.approval.approval_id)
        if item.approval.approval_id == "APR-000001":
            raise RuntimeError("something went wrong")
        return settle(item)

    held.settlement._settle = first_fails

    assert held.settlement.run_once() == 1
    assert calls == ["APR-000001", "APR-000002"]
    assert list(desk.closures) == ["APR-000002"]


def test_an_actions_id_is_on_its_own_lines_only(
    held, desk, evaluate, refund, refund_session, logged
):
    second = large_refund(refund, amount="300.00")
    evaluate(second, session=refund_session, client=held)
    desk.decide("APR-000001", "approved")
    desk.decide("APR-000002", "approved")
    logged.clear()

    def fails(item):
        raise RuntimeError(f"the refund for {item.request.customer_scope} failed")

    held.settlement._settle = fails
    held.settlement.run_once()
    desk.unavailable = True
    held.settlement.run_once()

    assert logged == [
        ("could not settle APR-000001; trying again later", held.correlation_id),
        ("could not settle APR-000002; trying again later", second["correlation_id"]),
        ("could not collect settled approvals: ApprovalsUnavailable", None),
    ]


def test_the_lock_of_a_local_trail_is_held_once_at_a_time():
    trail = RecordedTrail(list)

    with trail.exclusive("a") as first, trail.exclusive("a") as second:
        assert (first, second) == (True, False)
    with trail.exclusive("a") as again, trail.exclusive("b") as other:
        assert (again, other) == (True, True)


def test_the_worker_settles_in_rounds_until_stopped():
    rounds = threading.Event()

    class Counting:
        count = 0

        def run_once(self):
            self.count += 1
            if self.count >= 2:
                rounds.set()
            return 0

    counting = Counting()
    worker = SettlementWorker(counting, interval_seconds=0.01)

    worker.start()
    assert rounds.wait(5)
    worker.stop(timeout=5)

    stopped_at = counting.count
    assert stopped_at >= 2
    assert counting.count == stopped_at


def test_a_held_action_without_an_approval_status_cannot_be_settled(held, desk):
    approval, request, _ = desk.held["APR-000001"]

    with pytest.raises(ValueError, match="not settled"):
        held.settlement._resolve(approval, request)


@pytest.mark.parametrize("interval", [0, -1])
def test_the_worker_needs_a_positive_interval(interval):
    with pytest.raises(ValueError, match="more than 0"):
        SettlementWorker(object(), interval_seconds=interval)


def test_without_an_approval_service_nothing_is_settled(gateway):
    assert gateway.app.state.settlement is None


def test_readiness_reports_the_approval_service(make_gateway, desk):
    gateway = make_gateway(approvals=desk)

    assert gateway.get("/readyz").json()["approvals"] == "ready"


def test_settled_status_values_come_from_the_approval_service():
    assert {status.value for status in ApprovalStatus if not status.open} == {
        "approved",
        "rejected",
        "expired",
    }


def incidents(audit, correlation_id):
    return [
        event.payload
        for event in audit.for_correlation(correlation_id)
        if event.event_type is AuditEventType.INCIDENT_OPENED
    ]


def test_an_approved_freeze_that_runs_opens_a_critical_incident(
    make_gateway, evaluate, action, session_token, desk, bank, audit, risk
):
    risk.risk_score = 0.5
    gateway = make_gateway(approvals=desk)
    body = action(
        task_type="dispute",
        tool_name="freeze_account",
        arguments={"account_id": "ACC-00000123", "reason": "Card used abroad"},
        provenance_labels={
            "account_id": "trusted_user_input",
            "reason": "trusted_user_input",
        },
    )
    outcome = evaluate(
        body, session=session_token(task_type="dispute"), client=gateway
    ).json()
    assert outcome["decision"]["reason_codes"] == ["HIGH_RISK"]
    assert incidents(audit, body["correlation_id"]) == []

    desk.decide("APR-000001", "approved", maker=None)
    gateway.app.state.settlement.run_once()

    assert tool_calls(bank) == ["/v1/tools/freeze_account"]
    assert kinds(audit, body["correlation_id"])[-2:] == [
        "action_executed",
        "incident_opened",
    ]
    [incident] = incidents(audit, body["correlation_id"])
    assert (incident["kind"], incident["severity"]) == ("fraud_report", "critical")
    assert check_completeness(audit.events).ok


def test_an_approved_refund_a_control_now_refuses_opens_an_incident(
    held, desk, bank, audit, policy
):
    assert incidents(audit, held.correlation_id) == []
    desk.decide("APR-000001", "approved")
    policy.down = True

    held.settlement.run_once()

    assert tool_calls(bank) == []
    assert kinds(audit, held.correlation_id)[-2:] == [
        "action_stopped",
        "incident_opened",
    ]
    [incident] = incidents(audit, held.correlation_id)
    assert (incident["kind"], incident["severity"]) == ("control_failure", "medium")
    assert check_completeness(audit.events).ok


def test_an_action_that_opened_an_incident_when_held_opens_no_second_one(
    make_gateway, evaluate, refund, refund_session, desk, audit, policy
):
    policy.hold = SPEEDING
    gateway = make_gateway(approvals=desk)
    body = large_refund(refund)
    evaluate(body, session=refund_session, client=gateway)
    [held] = incidents(audit, body["correlation_id"])
    assert (held["kind"], held["severity"]) == ("abnormal_sequence", "medium")
    desk.decide("APR-000001", "approved")
    policy.down = True

    gateway.app.state.settlement.run_once()

    assert kinds(audit, body["correlation_id"])[-1] == "action_stopped"
    assert incidents(audit, body["correlation_id"]) == [held]
    assert check_completeness(audit.events).ok


def test_a_stop_cut_short_still_opens_its_incident(held, desk, audit, policy):
    desk.decide("APR-000001", "approved")
    policy.down = True
    settlement = held.settlement
    original = settlement._final
    settlement._final = lambda *args: None
    settlement._open_incident = lambda *args: None
    desk.closing_fails = 1

    settlement.run_once()
    assert incidents(audit, held.correlation_id) == []
    settlement._final = original
    del settlement._open_incident
    settlement.run_once()

    assert kinds(audit, held.correlation_id)[-3:] == [
        "approval_decided",
        "action_stopped",
        "incident_opened",
    ]
    [incident] = incidents(audit, held.correlation_id)
    assert incident["kind"] == "control_failure"
    assert check_completeness(audit.events).ok
