"""Contracts of the approval service (US-03, ADR-020).

The gateway hands a held action to the approval service (HeldAction) and gets a
ticket back. Staff decide it there: a refund in two steps, an approval maker's review
and then an approval checker's decision, and any other held action in one step by a
checker (RAP-4.1, AAP-6.1). The gateway collects each settled request
(SettledApproval), pays or stops the held action, and reports what it did
(ApprovalClosure).

StaffMember and ApprovalRequest have the fields of the entities of the same names in
data/synthetic/models.py, with the same rules; tests/test_contracts_match_schema.py
fails if the two drift apart.
"""

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Self

from pydantic import AwareDatetime, Field, JsonValue, StringConstraints, model_validator

from sentinel_contracts.actions import (
    Contract,
    ProtectedActionRequest,
    Provenance,
    ReasonCode,
    Summary,
    TaskType,
)
from sentinel_contracts.identifiers import (
    AgentId,
    ApprovalId,
    CorrelationId,
    CustomerId,
    SessionId,
    StaffId,
    ToolName,
)
from sentinel_contracts.risk import RiskAssessment

REFUND_TOOL = "issue_refund"
"""The tool whose held calls are decided in two steps (RAP-4.1)."""

MIN_LAPSE_MINUTES = 1
MAX_LAPSE_MINUTES = 24 * 60
"""A held action lapses within 24 hours (RAP-4.4); an administrator or an auditor may
set a shorter time for testing and demonstrations, down to one minute."""
DEFAULT_LAPSE_MINUTES = MAX_LAPSE_MINUTES

MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_LENGTH = 200
MAX_COMMENT_LENGTH = 500

Comment = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=3, max_length=MAX_COMMENT_LENGTH
    ),
]
DisplayName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=2, max_length=80)
]
Password = Annotated[
    str,
    StringConstraints(min_length=MIN_PASSWORD_LENGTH, max_length=MAX_PASSWORD_LENGTH),
]


class StaffRole(StrEnum):
    """What a member of staff may do. One person may hold several roles."""

    APPROVAL_MAKER = "approval_maker"
    """Reviews a held refund and declines it or passes it to a checker."""
    APPROVAL_CHECKER = "approval_checker"
    """Approves or rejects a refund a maker passed on, or any other held action."""
    ANALYST = "analyst"
    """Sees every request and its status, and downloads reports; decides nothing."""
    ADMINISTRATOR = "administrator"
    """Creates staff, sets their roles and the lapse time, and sees every detail."""
    AUDITOR = "auditor"
    """Sees every request, report, member of staff and change in full, and sets the
    lapse time; decides nothing and changes no one's account (US-35, ADR-023)."""


MAX_ROLES = len(StaffRole)
"""One person may hold every role at once, each listed once."""


class ApprovalKind(StrEnum):
    REFUND = "refund"
    """A maker's review, then a checker's decision."""
    OTHER = "other"
    """A checker's decision alone."""

    @classmethod
    def for_tool(cls, tool_name: str) -> "ApprovalKind":
        return cls.REFUND if tool_name == REFUND_TOOL else cls.OTHER


class ApprovalStatus(StrEnum):
    PENDING_REVIEW = "pending_review"
    """A refund waiting for an approval maker."""
    PENDING_APPROVAL = "pending_approval"
    """Waiting for an approval checker."""
    APPROVED = "approved"
    REJECTED = "rejected"
    """Declined by the maker or rejected by the checker."""
    EXPIRED = "expired"
    """Not decided before it lapsed."""

    @property
    def open(self) -> bool:
        return self in (ApprovalStatus.PENDING_REVIEW, ApprovalStatus.PENDING_APPROVAL)


class MakerDecision(StrEnum):
    PROCEED = "proceed"
    DECLINE = "decline"


class CheckerDecision(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"


class ApprovalOutcome(StrEnum):
    """What the gateway did once the request was settled."""

    EXECUTED = "executed"
    """The held call reached the bank."""
    STOPPED = "stopped"
    """It did not: rejected, lapsed, or refused when checked again at payment."""


class StaffMember(Contract):
    """A member of staff, without the password, which only the approval service holds."""

    staff_id: StaffId = Field(description="Username the member of staff signs in with")
    display_name: DisplayName = Field(description="Invented name shown on screens")
    roles: list[StaffRole] = Field(
        max_length=MAX_ROLES, description="What the member of staff may do"
    )
    active: bool = Field(description="False once an administrator disables the account")
    created_at: AwareDatetime = Field(description="When the account was created (UTC)")
    last_sign_in_at: AwareDatetime | None = Field(
        default=None, description="Last successful sign-in (UTC)"
    )

    @model_validator(mode="after")
    def _roles_are_listed_once(self) -> Self:
        if len(set(self.roles)) != len(self.roles):
            raise ValueError("a role is listed more than once")
        return self


class ApprovalRequest(Contract):
    """A held action and every decision taken on it."""

    approval_id: ApprovalId
    correlation_id: CorrelationId = Field(description="Held action")
    requested_by: AgentId = Field(description="Agent whose action is held")
    customer_id: CustomerId = Field(description="Customer the held action is for")
    tool_name: ToolName = Field(description="Tool the held action calls")
    kind: ApprovalKind
    reason: Summary = Field(description="Why the action needs a person")
    status: ApprovalStatus
    maker_id: StaffId | None = None
    maker_decision: MakerDecision | None = None
    maker_comment: Comment | None = None
    made_at: AwareDatetime | None = None
    checker_id: StaffId | None = None
    checker_decision: CheckerDecision | None = None
    checker_comment: Comment | None = None
    checked_at: AwareDatetime | None = None
    created_at: AwareDatetime
    expires_at: AwareDatetime = Field(description="When an undecided request lapses")
    outcome: ApprovalOutcome | None = None
    closed_at: AwareDatetime | None = Field(
        default=None, description="When the gateway acted on the decision"
    )

    @model_validator(mode="after")
    def _steps_are_consistent(self) -> Self:
        maker = (self.maker_id, self.maker_decision, self.maker_comment, self.made_at)
        checker = (
            self.checker_id,
            self.checker_decision,
            self.checker_comment,
            self.checked_at,
        )
        for name, step in (("maker", maker), ("checker", checker)):
            if any(v is not None for v in step) and any(v is None for v in step):
                raise ValueError(
                    f"the {name}'s step needs its ID, decision, comment and time together"
                )
        made, checked = self.maker_id is not None, self.checker_id is not None
        if self.expires_at <= self.created_at:
            raise ValueError("expires_at must be after created_at")
        if made and self.kind is not ApprovalKind.REFUND:
            raise ValueError("only a refund has a maker's step")
        if made and checked and self.maker_id == self.checker_id:
            raise ValueError("the maker and the checker must be different people")
        times = [t for t in (self.made_at, self.checked_at) if t is not None]
        if any(not self.created_at <= t <= self.expires_at for t in times) or (
            times != sorted(times)
        ):
            raise ValueError(
                "each step must fall between created_at and expires_at, the maker's first"
            )
        if not self._status_matches_steps(made, checked):
            raise ValueError(
                f"the steps taken do not match the status {self.status.value}"
            )
        if (self.outcome is None) != (self.closed_at is None):
            raise ValueError("outcome and closed_at go together")
        if self.outcome is not None and self.status.open:
            raise ValueError("only a settled request has an outcome")
        if (
            self.outcome is ApprovalOutcome.EXECUTED
            and self.status is not ApprovalStatus.APPROVED
        ):
            raise ValueError("only an approved request can be executed")
        return self

    def _status_matches_steps(self, made: bool, checked: bool) -> bool:
        two_steps = self.kind is ApprovalKind.REFUND
        proceeded = self.maker_decision is MakerDecision.PROCEED
        passed_on = proceeded if two_steps else True
        match self.status:
            case ApprovalStatus.PENDING_REVIEW:
                return two_steps and not made and not checked
            case ApprovalStatus.PENDING_APPROVAL:
                return not checked and (proceeded if two_steps else not made)
            case ApprovalStatus.APPROVED:
                return self.checker_decision is CheckerDecision.APPROVE and passed_on
            case ApprovalStatus.REJECTED:
                declined = self.maker_decision is MakerDecision.DECLINE and not checked
                rejected = self.checker_decision is CheckerDecision.REJECT and passed_on
                return declined or rejected
            case ApprovalStatus.EXPIRED:
                return not checked and self.maker_decision is not MakerDecision.DECLINE

    def lapsed(self, now: datetime) -> bool:
        """True when the request is still open but its time has run out."""
        return self.status.open and now >= self.expires_at


class HeldAction(Contract):
    """What the gateway sends when it holds an action for a person (FR-10)."""

    request: ProtectedActionRequest = Field(
        description="The held call, as Vera sent it"
    )
    reason: Summary = Field(description="The decision's own sentence")
    reason_codes: list[ReasonCode] = Field(
        min_length=1, description="Why it was held, most important first"
    )
    risk: RiskAssessment | None = Field(
        default=None, description="The risk engine's score, when there was one"
    )
    held_at: AwareDatetime

    @model_validator(mode="after")
    def _reasons_and_score_fit_the_request(self) -> Self:
        if len(set(self.reason_codes)) != len(self.reason_codes):
            raise ValueError("reason_codes must not repeat")
        if (
            self.risk is not None
            and self.risk.correlation_id != self.request.correlation_id
        ):
            raise ValueError("the risk score belongs to another action")
        return self

    @property
    def kind(self) -> ApprovalKind:
        return ApprovalKind.for_tool(self.request.tool_name)


class ApprovalTicket(Contract):
    """The approval service's answer to a HeldAction."""

    approval_id: ApprovalId
    status: ApprovalStatus
    expires_at: AwareDatetime


class HeldCall(Contract):
    """The held call as staff see it. Only administrators and auditors see the
    account and transaction numbers in full; everyone else sees their last four
    digits."""

    tool_name: ToolName
    task_type: TaskType
    agent_id: AgentId
    session_id: SessionId
    customer_id: CustomerId
    arguments: dict[str, JsonValue]
    provenance_labels: dict[str, Provenance]
    requested_at: AwareDatetime


class ApprovalDetail(Contract):
    """One approval request with everything RAP-4.2 says the approver sees."""

    approval: ApprovalRequest
    call: HeldCall
    reason_codes: list[ReasonCode]
    risk: RiskAssessment | None
    pending_role: StaffRole | None = Field(
        description="Who may act next: the maker or the checker role; empty once settled"
    )
    pending_with: list[StaffId] = Field(
        description="The active staff who hold that role and may act on this request"
    )
    masked: bool = Field(
        description="True when account and transaction numbers are shown in part"
    )
    outcome_reason_codes: list[ReasonCode] = Field(
        default_factory=list,
        description="Why the gateway paid or stopped the action, once it has",
    )


class SettledApproval(Contract):
    """A settled request the gateway has not acted on yet, with the call it holds."""

    approval: ApprovalRequest
    request: ProtectedActionRequest
    reason_codes: list[ReasonCode] = Field(min_length=1)

    @model_validator(mode="after")
    def _is_settled_and_open_for_the_gateway(self) -> Self:
        if self.approval.status.open or self.approval.outcome is not None:
            raise ValueError("only a settled request not yet acted on is handed back")
        if self.request.correlation_id != self.approval.correlation_id:
            raise ValueError("the held call belongs to another request")
        return self


class ApprovalClosure(Contract):
    """What the gateway reports once it has paid or stopped a settled request."""

    outcome: ApprovalOutcome
    reason_codes: list[ReasonCode] = Field(
        min_length=1, description="The reasons recorded with the final outcome"
    )
    closed_at: AwareDatetime


class MakerReview(Contract):
    decision: MakerDecision
    comment: Comment


class CheckerReview(Contract):
    decision: CheckerDecision
    comment: Comment


class SignIn(Contract):
    staff_id: Annotated[str, StringConstraints(min_length=1, max_length=40)]
    password: Annotated[str, StringConstraints(min_length=1, max_length=200)]


class SignedIn(Contract):
    token: str
    staff: StaffMember
    expires_at: AwareDatetime


class NewStaffMember(Contract):
    staff_id: StaffId
    display_name: DisplayName
    roles: list[StaffRole] = Field(min_length=1, max_length=MAX_ROLES)
    password: Password

    @model_validator(mode="after")
    def _roles_are_listed_once(self) -> Self:
        if len(set(self.roles)) != len(self.roles):
            raise ValueError("a role is listed more than once")
        return self


class StaffChange(Contract):
    """An administrator's change to another member of staff."""

    roles: list[StaffRole] | None = Field(default=None, max_length=MAX_ROLES)
    active: bool | None = None

    @model_validator(mode="after")
    def _changes_something(self) -> Self:
        if self.roles is None and self.active is None:
            raise ValueError("give roles, active or both")
        if self.roles is not None and len(set(self.roles)) != len(self.roles):
            raise ValueError("a role is listed more than once")
        return self


class LapseSetting(Contract):
    lapse_minutes: int = Field(ge=MIN_LAPSE_MINUTES, le=MAX_LAPSE_MINUTES)


class ApprovalSettings(Contract):
    lapse_minutes: int = Field(ge=MIN_LAPSE_MINUTES, le=MAX_LAPSE_MINUTES)
    updated_by: StaffId | None = None
    updated_at: AwareDatetime | None = None


class AdminAction(StrEnum):
    CREATED_STAFF = "created_staff"
    CHANGED_ROLES = "changed_roles"
    DISABLED_STAFF = "disabled_staff"
    ENABLED_STAFF = "enabled_staff"
    SET_LAPSE = "set_lapse"


class AdminChange(Contract):
    """One change to staff or to the lapse time, made by an administrator, or by an
    auditor for the lapse time; kept by the approval service and never altered."""

    changed_at: AwareDatetime
    changed_by: StaffId
    action: AdminAction
    subject: Annotated[str, StringConstraints(min_length=1, max_length=40)] = Field(
        description="The member of staff or the setting that changed"
    )
    detail: Summary
