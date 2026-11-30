"""Contracts shared by Vera, the Sentinel Gateway, the risk engine, the explanation
service and the protected tools (ADR-010, ADR-012, ADR-017, ADR-019).
"""

from sentinel_contracts.actions import (
    ActionOutcome,
    Decision,
    ExecutionError,
    ExecutionResult,
    ExecutionStatus,
    GovernanceDecision,
    ProtectedActionRequest,
    Provenance,
    ReasonCode,
    TaskType,
)
from sentinel_contracts.audit import AuditEventType, AuditRecord
from sentinel_contracts.execution_token import (
    TOKEN_HEADER,
    ReplayGuard,
    TokenClaims,
    TokenError,
    arguments_digest,
    issue_token,
    load_key,
    verify_token,
)
from sentinel_contracts.explanations import (
    ExplainRequest,
    Explanation,
    ExplanationEvidence,
    ExplanationSource,
    FallbackReason,
    SectionId,
)
from sentinel_contracts.ownership import OwnershipAnswer, OwnershipQuery
from sentinel_contracts.risk import (
    PastAction,
    RiskAssessment,
    RiskBand,
    RiskThresholds,
    ScoreRequest,
)
from sentinel_contracts.session_token import (
    SESSION_HEADER,
    SessionClaims,
    issue_session_token,
    verify_session_token,
)

__all__ = [
    "SESSION_HEADER",
    "TOKEN_HEADER",
    "ActionOutcome",
    "AuditEventType",
    "AuditRecord",
    "Decision",
    "ExecutionError",
    "ExecutionResult",
    "ExecutionStatus",
    "ExplainRequest",
    "Explanation",
    "ExplanationEvidence",
    "ExplanationSource",
    "FallbackReason",
    "GovernanceDecision",
    "OwnershipAnswer",
    "OwnershipQuery",
    "PastAction",
    "ProtectedActionRequest",
    "Provenance",
    "ReasonCode",
    "ReplayGuard",
    "RiskAssessment",
    "RiskBand",
    "RiskThresholds",
    "ScoreRequest",
    "SectionId",
    "SessionClaims",
    "TaskType",
    "TokenClaims",
    "TokenError",
    "arguments_digest",
    "issue_session_token",
    "issue_token",
    "load_key",
    "verify_session_token",
    "verify_token",
]
