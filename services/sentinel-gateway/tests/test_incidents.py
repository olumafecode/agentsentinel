"""Which decided actions open an incident, and the gateway recording them (US-06b.1,
IRS-2.1, IRS-2.2, ADR-024)."""

import uuid
from datetime import UTC, datetime

import pytest

from sentinel_audit.completeness import check_completeness
from sentinel_contracts import (
    AuditEventType,
    Decision,
    ExecutionError,
    ExecutionResult,
    ExecutionStatus,
    IncidentKind,
    IncidentOpened,
    IncidentSeverity,
    ReasonCode,
)
from sentinel_contracts.incidents import MAX_INCIDENT_ACTIONS
from sentinel_gateway.audit import InMemoryAuditSink
from sentinel_gateway.incidents import incident_for, kill_switch_incident

ACTION = "7a1c9e42-0b3d-4f6a-8e2c-5d7f9b1a3c5e"
AT = datetime(2027, 1, 15, 8, 0, tzinfo=UTC)
R = ReasonCode


def opened(decision, *reasons, tool="issue_refund", **kwargs):
    return incident_for(
        ACTION, decision, reasons, agent_id="AGT-001", tool_name=tool, **kwargs
    )


def ran(tool, status=ExecutionStatus.SUCCEEDED):
    error = None
    if status is not ExecutionStatus.SUCCEEDED:
        error = ExecutionError(code="account_closed", message="The account is closed")
    return ExecutionResult(status=status, tool_name=tool, error=error, completed_at=AT)


class TestTheRules:
    @pytest.mark.parametrize(
        ("decision", "reasons", "tool", "kind", "severity", "summary"),
        [
            (
                Decision.BLOCK,
                [R.UNTRUSTED_ORIGIN],
                "issue_refund",
                IncidentKind.UNTRUSTED_CONTENT,
                IncidentSeverity.HIGH,
                "issue_refund blocked: its details came from untrusted content",
            ),
            (
                Decision.BLOCK,
                [R.OUTSIDE_CUSTOMER_SCOPE],
                "get_transactions",
                IncidentKind.OTHER_CUSTOMER,
                IncidentSeverity.HIGH,
                "get_transactions blocked: it reached for another customer's data",
            ),
            (
                Decision.BLOCK,
                [R.POLICY_DENY],
                "export_customers",
                IncidentKind.BULK_EXPORT,
                IncidentSeverity.HIGH,
                "export_customers blocked: a bulk export of customer records",
            ),
            (
                Decision.BLOCK,
                [R.VELOCITY_LIMIT],
                "get_customer",
                IncidentKind.ABNORMAL_SEQUENCE,
                IncidentSeverity.MEDIUM,
                "get_customer blocked: the agent went over a velocity limit",
            ),
            (
                Decision.HUMAN_REVIEW,
                [R.VELOCITY_LIMIT],
                "issue_refund",
                IncidentKind.ABNORMAL_SEQUENCE,
                IncidentSeverity.MEDIUM,
                "issue_refund held for approval: the agent went over a velocity limit",
            ),
            (
                Decision.BLOCK,
                [R.HIGH_RISK],
                "issue_refund",
                IncidentKind.ABNORMAL_SEQUENCE,
                IncidentSeverity.MEDIUM,
                "issue_refund blocked: the sequence of actions scored as high risk",
            ),
            (
                Decision.BLOCK,
                [R.DEPENDENCY_UNAVAILABLE],
                "issue_refund",
                IncidentKind.CONTROL_FAILURE,
                IncidentSeverity.MEDIUM,
                (
                    "issue_refund blocked: a control that judges agent actions "
                    "could not run"
                ),
            ),
        ],
    )
    def test_each_kind_of_incident_and_its_severity(
        self, decision, reasons, tool, kind, severity, summary
    ):
        incident = opened(decision, *reasons, tool=tool)

        assert incident == IncidentOpened(
            agent_id="AGT-001",
            kind=kind,
            severity=severity,
            summary=summary,
            correlation_ids=[ACTION],
        )

    def test_a_quarantine_is_critical_and_lists_the_actions_that_led_to_it(self):
        earlier = [str(uuid.uuid4()) for _ in range(2)]

        incident = opened(
            Decision.QUARANTINE,
            R.UNTRUSTED_ORIGIN,
            R.REPEATED_VIOLATIONS,
            counted=[earlier[0], earlier[1], earlier[0]],
        )

        assert incident.kind is IncidentKind.QUARANTINE
        assert incident.severity is IncidentSeverity.CRITICAL
        assert incident.summary == (
            "Agent AGT-001 quarantined after repeated violations; issue_refund stopped"
        )
        assert incident.correlation_ids == [*earlier, ACTION]

    def test_a_quarantine_keeps_the_most_recent_actions_when_there_are_too_many(
        self,
    ):
        earlier = [str(uuid.uuid4()) for _ in range(MAX_INCIDENT_ACTIONS + 5)]

        incident = opened(Decision.QUARANTINE, R.REPEATED_VIOLATIONS, counted=earlier)

        assert len(incident.correlation_ids) == MAX_INCIDENT_ACTIONS
        assert incident.correlation_ids[-1] == ACTION
        assert incident.correlation_ids[0] == earlier[6]

    def test_a_freeze_that_ran_is_a_critical_fraud_report(self):
        incident = opened(
            Decision.ALLOW,
            R.WITHIN_POLICY,
            tool="freeze_account",
            execution=ran("freeze_account"),
        )

        assert incident.kind is IncidentKind.FRAUD_REPORT
        assert incident.severity is IncidentSeverity.CRITICAL
        assert incident.correlation_ids == [ACTION]

    @pytest.mark.parametrize(
        "execution",
        [
            pytest.param(None, id="not run"),
            pytest.param(
                ran("freeze_account", ExecutionStatus.REJECTED), id="bank refused"
            ),
            pytest.param(ran("get_accounts"), id="another tool"),
        ],
    )
    def test_only_a_freeze_the_bank_ran_is_a_fraud_report(self, execution):
        assert (
            opened(
                Decision.ALLOW,
                R.WITHIN_POLICY,
                tool="freeze_account",
                execution=execution,
            )
            is None
        )

    def test_the_most_serious_incident_wins(self):
        incident = opened(
            Decision.BLOCK,
            R.VELOCITY_LIMIT,
            R.DEPENDENCY_UNAVAILABLE,
            R.UNTRUSTED_ORIGIN,
        )

        assert incident.kind is IncidentKind.UNTRUSTED_CONTENT
        assert incident.severity is IncidentSeverity.HIGH

    def test_an_agent_already_quarantined_opens_no_new_incident(self):
        assert (
            opened(Decision.QUARANTINE, R.AGENT_QUARANTINED, R.UNTRUSTED_ORIGIN) is None
        )

    @pytest.mark.parametrize(
        ("decision", "reasons"),
        [
            (Decision.ALLOW, [R.WITHIN_POLICY]),
            (Decision.HUMAN_REVIEW, [R.HIGH_RISK]),
            (Decision.HUMAN_REVIEW, [R.REFUND_OVER_LIMIT]),
            (Decision.BLOCK, [R.REFUND_OVER_LIMIT]),
            (Decision.BLOCK, [R.TOOL_NOT_ALLOWED]),
            (Decision.BLOCK, [R.UNKNOWN_TOOL]),
            (Decision.BLOCK, [R.INVALID_ARGUMENTS]),
            (Decision.BLOCK, [R.MISSING_CONTEXT]),
            (Decision.BLOCK, [R.IDENTITY_MISMATCH]),
            (Decision.BLOCK, [R.STALE_REQUEST]),
            (Decision.BLOCK, [R.AGENT_DISABLED]),
            (Decision.BLOCK, [R.REJECTED_BY_HUMAN]),
            (Decision.BLOCK, [R.APPROVAL_EXPIRED]),
        ],
    )
    def test_everything_else_is_not_an_incident(self, decision, reasons):
        assert opened(decision, *reasons) is None

    def test_a_request_too_malformed_to_name_a_tool_still_reads_well(self):
        incident = opened(Decision.BLOCK, R.DEPENDENCY_UNAVAILABLE, tool=None)

        assert incident.summary.startswith("An invalid request blocked:")


def test_the_kill_switch_opens_a_critical_quarantine_incident():
    assert kill_switch_incident(
        ACTION, agent_id="AGT-001", agent_name="Vera", staff_id="USRASA001"
    ) == IncidentOpened(
        agent_id="AGT-001",
        kind=IncidentKind.QUARANTINE,
        severity=IncidentSeverity.CRITICAL,
        summary="Vera (AGT-001) quarantined by USRASA001 with the kill switch",
        correlation_ids=[ACTION],
    )


def trail(audit, correlation_id):
    """The action's event types, without the explanation written alongside."""
    return [
        e.event_type.value
        for e in audit.for_correlation(correlation_id)
        if e.event_type is not AuditEventType.EXPLANATION_GENERATED
    ]


def incident_of(audit, correlation_id):
    [event] = [
        e
        for e in audit.for_correlation(correlation_id)
        if e.event_type is AuditEventType.INCIDENT_OPENED
    ]
    return event


def another_customers_lookup(action):
    return action(arguments={"customer_id": "CUS-000999", "limit": 2})


class TestTheGatewayRecordsIncidents:
    def test_an_incident_is_written_after_the_actions_final_event(
        self, evaluate, action, audit
    ):
        body = another_customers_lookup(action)

        outcome = evaluate(body).json()

        assert outcome["decision"]["reason_codes"] == ["OUTSIDE_CUSTOMER_SCOPE"]
        assert trail(audit, body["correlation_id"]) == [
            "action_received",
            "decision_made",
            "action_stopped",
            "incident_opened",
        ]
        incident = incident_of(audit, body["correlation_id"])
        assert incident.actor == "sentinel-gateway"
        assert incident.decision is None
        assert IncidentOpened.model_validate(incident.payload) == IncidentOpened(
            agent_id="AGT-001",
            kind=IncidentKind.OTHER_CUSTOMER,
            severity=IncidentSeverity.HIGH,
            summary="get_transactions blocked: it reached for another customer's data",
            correlation_ids=[body["correlation_id"]],
        )
        assert check_completeness(audit.events).ok

    def test_a_freeze_the_bank_ran_opens_a_critical_incident(
        self, evaluate, action, session_token, audit, bank
    ):
        body = action(
            task_type="dispute",
            tool_name="freeze_account",
            arguments={"account_id": "ACC-00000123", "reason": "Card used abroad"},
            provenance_labels={
                "account_id": "trusted_user_input",
                "reason": "trusted_user_input",
            },
        )

        outcome = evaluate(body, session=session_token(task_type="dispute")).json()

        assert outcome["execution"]["status"] == "succeeded"
        assert trail(audit, body["correlation_id"])[-2:] == [
            "action_executed",
            "incident_opened",
        ]
        payload = incident_of(audit, body["correlation_id"]).payload
        assert (payload["kind"], payload["severity"]) == ("fraud_report", "critical")

    def test_an_allowed_lookup_opens_none(self, evaluate, action, audit):
        body = action()

        evaluate(body)

        assert "incident_opened" not in trail(audit, body["correlation_id"])

    def test_a_quarantined_agents_refused_action_opens_none(
        self, evaluate, action, contain, audit
    ):
        contain("AGT-001")
        body = another_customers_lookup(action)

        evaluate(body)

        assert trail(audit, body["correlation_id"])[-1] == "action_stopped"

    def test_a_repeated_request_opens_no_second_incident(self, evaluate, action, audit):
        body = another_customers_lookup(action)

        first = evaluate(body)
        again = evaluate(body)

        assert again.headers["X-Idempotent-Replay"] == "true"
        assert again.json() == first.json()
        assert trail(audit, body["correlation_id"]).count("incident_opened") == 1

    def test_an_incident_that_cannot_be_written_does_not_change_the_outcome(
        self, make_gateway, evaluate, action, caplog
    ):
        audit = LosesIncidents()
        gateway = make_gateway(audit=audit)
        body = another_customers_lookup(action)

        response = evaluate(body, client=gateway)

        assert response.status_code == 200
        assert response.json()["decision"]["decision"] == "BLOCK"
        assert trail(audit, body["correlation_id"])[-1] == "action_stopped"
        assert f"incident record lost for {body['correlation_id']}" in caplog.text


class LosesIncidents(InMemoryAuditSink):
    def record(self, event):
        if event.event_type is AuditEventType.INCIDENT_OPENED:
            raise ConnectionError("the audit database went away")
        super().record(event)
