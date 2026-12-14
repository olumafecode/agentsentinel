"""The live contracts and the stored synthetic schema must describe the same data."""

import json
from pathlib import Path
from typing import get_args

import pytest

from data.synthetic import models
from sentinel_contracts import (
    SessionClaims,
    actions,
    approvals,
    audit,
    explanations,
    identifiers,
    incidents,
    risk,
)

EXAMPLES = json.loads(
    (
        Path(__file__).resolve().parents[1] / "data" / "synthetic" / "examples.json"
    ).read_text(encoding="utf-8")
)


@pytest.mark.parametrize(
    ("contract_enum", "schema_enum"),
    [
        (actions.Decision, models.Decision),
        (actions.Provenance, models.Provenance),
        (actions.TaskType, models.TaskType),
        (audit.AuditEventType, models.AuditEventType),
        (risk.RiskBand, models.RiskBand),
        (approvals.StaffRole, models.StaffRole),
        (approvals.ApprovalKind, models.ApprovalKind),
        (approvals.ApprovalStatus, models.ApprovalStatus),
        (approvals.MakerDecision, models.MakerDecision),
        (approvals.CheckerDecision, models.CheckerDecision),
        (approvals.ApprovalOutcome, models.ApprovalOutcome),
        (incidents.IncidentSeverity, models.IncidentSeverity),
        (incidents.IncidentStatus, models.IncidentStatus),
    ],
)
def test_enumerations_have_the_same_values(contract_enum, schema_enum):
    assert {m.value for m in contract_enum} == {m.value for m in schema_enum}


@pytest.mark.parametrize(
    "name",
    [
        "CustomerId",
        "AccountId",
        "TransactionId",
        "AgentId",
        "SessionId",
        "ApprovalId",
        "IncidentId",
        "StaffId",
        "CorrelationId",
        "SemVer",
        "ToolName",
        "EventId",
        "Sha256",
    ],
)
def test_identifier_formats_are_the_same(name):
    contract_pattern = get_args(getattr(identifiers, name))[1].pattern
    schema_pattern = get_args(getattr(models, name))[1].pattern
    assert contract_pattern == schema_pattern


def test_a_stored_tool_call_is_a_valid_live_request():
    request = actions.ProtectedActionRequest.model_validate(EXAMPLES["ToolCall"])
    stored = models.ToolCall.model_validate(EXAMPLES["ToolCall"])
    assert request.model_dump(mode="json") == stored.model_dump(mode="json")


def test_reason_codes_in_examples_are_known():
    assert set(EXAMPLES["AuditEvent"]["payload"]["reason_codes"]) <= {
        r.value for r in actions.ReasonCode
    }


def test_an_audit_record_is_an_audit_event_without_its_chain_fields():
    chain_fields = {"event_id", "previous_event_hash", "event_hash"}
    assert set(audit.AuditRecord.model_fields) == (
        set(models.AuditEvent.model_fields) - chain_fields
    )
    stored = models.AuditEvent.model_validate(EXAMPLES["AuditEvent"])
    record = audit.AuditRecord.model_validate(
        stored.model_dump(mode="json", exclude=chain_fields)
    )
    assert record.model_dump(mode="json") == stored.model_dump(
        mode="json", exclude=chain_fields
    )


def test_session_claims_carry_the_user_session_fields():
    session = models.UserSession.model_validate(EXAMPLES["UserSession"])
    claims = SessionClaims(
        session_id=session.session_id,
        customer_id=session.customer_id,
        agent_id=session.agent_id,
        task_type=session.task_type.value,
        channel=session.channel,
        issuer="veridane-identity",
        audience="sentinel-gateway",
        issued_at=int(session.started_at.timestamp()),
        expires_at=int(session.expires_at.timestamp()),
    )
    shared = {"session_id", "customer_id", "agent_id", "task_type", "channel"}
    assert shared <= set(models.UserSession.model_fields)
    assert claims.model_dump(mode="json", include=shared) == session.model_dump(
        mode="json", include=shared
    )


def test_a_risk_assessment_is_the_stored_entity_with_its_thresholds():
    assert set(risk.RiskAssessment.model_fields) == (
        set(models.RiskAssessment.model_fields) | {"thresholds"}
    )
    stored = models.RiskAssessment.model_validate(EXAMPLES["RiskAssessment"])
    live = risk.RiskAssessment.model_validate(
        {
            **stored.model_dump(mode="json"),
            "thresholds": {"review_threshold": 0.6, "block_threshold": 0.85},
        }
    )
    assert live.model_dump(mode="json", exclude={"thresholds"}) == stored.model_dump(
        mode="json"
    )


def test_a_stored_tool_call_is_a_valid_past_action_once_it_has_a_decision():
    past = risk.PastAction.model_validate({**EXAMPLES["ToolCall"], "decision": "ALLOW"})
    stored = models.ToolCall.model_validate(EXAMPLES["ToolCall"])
    assert past.model_dump(mode="json", exclude={"decision"}) == stored.model_dump(
        mode="json"
    )


def test_stored_explanation_evidence_is_the_live_contract():
    assert set(explanations.ExplanationEvidence.model_fields) == set(
        models.ExplanationEvidence.model_fields
    )
    stored = models.ExplanationEvidence.model_validate(EXAMPLES["ExplanationEvidence"])
    live = explanations.ExplanationEvidence.model_validate(
        EXAMPLES["ExplanationEvidence"]
    )
    assert live.model_dump(mode="json") == stored.model_dump(mode="json")


@pytest.mark.parametrize(
    ("contract", "entity"),
    [
        (approvals.StaffMember, models.StaffMember),
        (approvals.ApprovalRequest, models.ApprovalRequest),
    ],
)
def test_stored_staff_and_approvals_are_the_live_contracts(contract, entity):
    name = entity.__name__
    assert set(contract.model_fields) == set(entity.model_fields)
    stored = entity.model_validate(EXAMPLES[name])
    live = contract.model_validate(EXAMPLES[name])
    assert live.model_dump(mode="json") == stored.model_dump(mode="json")


def test_an_incident_staff_read_is_the_stored_incident():
    assert set(incidents.Incident.model_fields) == set(models.Incident.model_fields)
    stored = models.Incident.model_validate(EXAMPLES["Incident"])
    live = incidents.Incident.model_validate(EXAMPLES["Incident"])
    assert live.model_dump(mode="json") == stored.model_dump(mode="json")
