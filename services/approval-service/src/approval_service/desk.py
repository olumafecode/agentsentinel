"""The rules for deciding held actions (RAP-4.1 to RAP-4.4, AAP-6.1).

A held refund is decided in two steps by two different people: an approval maker
reviews it and declines it, which ends it, or passes it on; then an approval checker
approves or rejects it. Any other held action goes straight to a checker. Each step
needs a written reason. A request that nobody settles in time lapses: it is marked
expired the next time anyone looks, so no background job is needed. The gateway
collects every settled request, pays or stops the held action, and reports back.
"""

import logging
from collections.abc import Iterable, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

from approval_service.access import (
    EVERY_ROLE,
    FULL_NUMBER_ROLES,
    LAPSE_ROLES,
    REPORT_ROLES,
    require,
)
from approval_service.errors import ServiceError
from approval_service.masking import mask_text, mask_value
from approval_service.reports import approvals_csv
from approval_service.store import (
    Clock,
    Held,
    RequestQuery,
    Store,
    StoreFull,
    utc_now,
)
from sentinel_contracts import (
    AdminAction,
    AdminChange,
    ApprovalClosure,
    ApprovalDetail,
    ApprovalOutcome,
    ApprovalRequest,
    ApprovalSettings,
    ApprovalStatus,
    ApprovalTicket,
    CheckerDecision,
    CheckerReview,
    HeldAction,
    HeldCall,
    LapseSetting,
    MakerDecision,
    MakerReview,
    SettledApproval,
    StaffMember,
    StaffRole,
)
from sentinel_telemetry import about

MAX_LISTED = 500
MAX_REPORT_ROWS = 10_000
MAX_SETTLED_BATCH = 100

log = logging.getLogger("approval_service")


class ApprovalDesk:
    def __init__(
        self, store: Store, *, default_lapse_minutes: int, clock: Clock = utc_now
    ) -> None:
        self._store = store
        self._default_lapse = default_lapse_minutes
        self._clock = clock

    # The gateway's side

    def hold(self, action: HeldAction) -> tuple[ApprovalTicket, bool]:
        """Open a request for a held action, or return the one already open for the
        same correlation ID. The flag is True for a new request."""
        about(action.request.correlation_id)
        now = self._now_after_expiry()
        lapse = timedelta(minutes=self.settings().lapse_minutes)
        try:
            held, created = self._store.add_request(
                action, created_at=now, expires_at=now + lapse
            )
        except StoreFull as exc:
            raise ServiceError(
                503, "store_full", "every approval ID has been given out"
            ) from exc
        if not created and held.action.request != action.request:
            raise ServiceError(
                409,
                "correlation_conflict",
                "another held action already has this correlation ID",
            )
        approval = held.approval
        if created:
            log.info(
                "holding %s as %s for %s",
                action.request.correlation_id,
                approval.approval_id,
                approval.status.value,
            )
        ticket = ApprovalTicket(
            approval_id=approval.approval_id,
            status=approval.status,
            expires_at=approval.expires_at,
        )
        return ticket, created

    def settled(self, limit: int = MAX_SETTLED_BATCH) -> list[SettledApproval]:
        """Settled requests the gateway has not acted on yet, oldest first."""
        self._now_after_expiry()
        return [
            SettledApproval(
                approval=held.approval,
                request=held.action.request,
                reason_codes=held.action.reason_codes,
            )
            for held in self._store.unclosed(min(limit, MAX_SETTLED_BATCH))
        ]

    def close(self, approval_id: str, closure: ApprovalClosure) -> ApprovalRequest:
        """Record what the gateway did with a settled request. Sending the same
        outcome again is harmless; a different one is refused."""
        self._now_after_expiry()
        approval = self._held(approval_id).approval
        if approval.status.open:
            raise ServiceError(
                409, "not_settled", f"{approval_id} has not been decided yet"
            )
        if approval.outcome is not None:
            return _same_outcome(approval, closure)
        if (
            closure.outcome is ApprovalOutcome.EXECUTED
            and approval.status is not ApprovalStatus.APPROVED
        ):
            raise ServiceError(
                409,
                "not_approved",
                f"{approval_id} was {approval.status.value}, so it cannot be executed",
            )
        if closure.closed_at < approval.created_at:
            raise ServiceError(
                422,
                "invalid_request",
                "closed_at is earlier than the request was created",
            )
        closed = _changed(
            approval, outcome=closure.outcome, closed_at=closure.closed_at
        )
        if self._store.close_request(closed, closure.reason_codes):
            log.info("%s closed as %s", approval_id, closure.outcome.value)
            return closed
        return _same_outcome(self._held(approval_id).approval, closure)

    # Staff

    def queue(self, viewer: StaffMember, query: RequestQuery) -> list[ApprovalDetail]:
        """Requests as ``viewer`` may see them, with who each one waits for."""
        require(viewer, EVERY_ROLE)
        self._now_after_expiry()
        found = self._store.find_requests(
            replace(query, limit=min(query.limit, MAX_LISTED))
        )
        staff = self._store.list_staff()
        return [_detail(viewer, held, staff) for held in found]

    def detail(self, viewer: StaffMember, approval_id: str) -> ApprovalDetail:
        require(viewer, EVERY_ROLE)
        self._now_after_expiry()
        return _detail(viewer, self._held(approval_id), self._store.list_staff())

    def review(
        self, maker: StaffMember, approval_id: str, review: MakerReview
    ) -> ApprovalDetail:
        """An approval maker's step on a held refund (RAP-4.1)."""
        require(maker, (StaffRole.APPROVAL_MAKER,))
        now = self._now_after_expiry()
        held = self._held(approval_id)
        _check_step(held.approval, ApprovalStatus.PENDING_REVIEW)
        status = (
            ApprovalStatus.PENDING_APPROVAL
            if review.decision is MakerDecision.PROCEED
            else ApprovalStatus.REJECTED
        )
        updated = _changed(
            held.approval,
            status=status,
            maker_id=maker.staff_id,
            maker_decision=review.decision,
            maker_comment=review.comment,
            made_at=now,
        )
        return self._save(maker, held, updated, ApprovalStatus.PENDING_REVIEW)

    def decide(
        self, checker: StaffMember, approval_id: str, review: CheckerReview
    ) -> ApprovalDetail:
        """An approval checker's decision (RAP-4.1, AAP-6.1)."""
        require(checker, (StaffRole.APPROVAL_CHECKER,))
        now = self._now_after_expiry()
        held = self._held(approval_id)
        _check_step(held.approval, ApprovalStatus.PENDING_APPROVAL)
        if held.approval.maker_id == checker.staff_id:
            raise ServiceError(
                403,
                "same_person",
                "you reviewed this refund as its approval maker, so another approval "
                "checker must decide it",
            )
        status = (
            ApprovalStatus.APPROVED
            if review.decision is CheckerDecision.APPROVE
            else ApprovalStatus.REJECTED
        )
        updated = _changed(
            held.approval,
            status=status,
            checker_id=checker.staff_id,
            checker_decision=review.decision,
            checker_comment=review.comment,
            checked_at=now,
        )
        return self._save(checker, held, updated, ApprovalStatus.PENDING_APPROVAL)

    def report(self, viewer: StaffMember, query: RequestQuery) -> str:
        """Every request that matches, oldest first, as CSV (analysts, administrators
        and auditors only)."""
        require(viewer, REPORT_ROLES)
        self._now_after_expiry()
        found = self._store.find_requests(
            replace(query, newest_first=False, limit=MAX_REPORT_ROWS)
        )
        staff = self._store.list_staff()
        return approvals_csv(_detail(viewer, held, staff) for held in found)

    # The lapse time (RAP-4.4)

    def lapse_setting(self, viewer: StaffMember) -> ApprovalSettings:
        """The lapse time, for anyone with a role."""
        require(viewer, EVERY_ROLE)
        return self.settings()

    def settings(self) -> ApprovalSettings:
        stored = self._store.lapse()
        if stored is not None:
            return stored
        return ApprovalSettings(lapse_minutes=self._default_lapse)

    def set_lapse(self, member: StaffMember, setting: LapseSetting) -> ApprovalSettings:
        """Set how long a held action waits, as an administrator or an auditor. It
        applies to actions held from now on, and the change log records who set it."""
        require(member, LAPSE_ROLES)
        now = self._clock()
        before = self.settings().lapse_minutes
        settings = ApprovalSettings(
            lapse_minutes=setting.lapse_minutes,
            updated_by=member.staff_id,
            updated_at=now,
        )
        change = AdminChange(
            changed_at=now,
            changed_by=member.staff_id,
            action=AdminAction.SET_LAPSE,
            subject="lapse_minutes",
            detail=(
                f"Changed the lapse time from {before} to "
                f"{setting.lapse_minutes} minutes."
            ),
        )
        self._store.set_lapse(settings, change)
        return settings

    def _save(
        self,
        actor: StaffMember,
        held: Held,
        updated: ApprovalRequest,
        expected: ApprovalStatus,
    ) -> ApprovalDetail:
        if not self._store.record_step(updated, expected=expected):
            current = self._held(updated.approval_id).approval
            _check_step(current, expected)
            raise ServiceError(
                409, "conflict", "the request changed meanwhile; look at it again"
            )
        log.info(
            "%s moved %s from %s to %s",
            actor.staff_id,
            updated.approval_id,
            expected.value,
            updated.status.value,
        )
        return _detail(actor, replace(held, approval=updated), self._store.list_staff())

    def _held(self, approval_id: str) -> Held:
        held = self._store.get_request(approval_id)
        if held is None:
            raise ServiceError(404, "not_found", f"there is no request {approval_id}")
        about(held.approval.correlation_id)
        return held

    def _now_after_expiry(self) -> datetime:
        """The time of this operation, after every request whose time is up by then
        has been marked expired."""
        now = self._clock()
        lapsed = self._store.expire_lapsed(now)
        if lapsed:
            log.info("%d request(s) lapsed without a decision", lapsed)
        return now


def pending(
    approval: ApprovalRequest, staff: Iterable[StaffMember]
) -> tuple[StaffRole | None, list[str]]:
    """The role a request waits for and the active staff who may take that step. A
    refund's maker is never among those who may check it."""
    if approval.status is ApprovalStatus.PENDING_REVIEW:
        role, excluded = StaffRole.APPROVAL_MAKER, None
    elif approval.status is ApprovalStatus.PENDING_APPROVAL:
        role, excluded = StaffRole.APPROVAL_CHECKER, approval.maker_id
    else:
        return None, []
    return role, [
        member.staff_id
        for member in staff
        if member.active and role in member.roles and member.staff_id != excluded
    ]


def _detail(
    viewer: StaffMember, held: Held, staff: Sequence[StaffMember]
) -> ApprovalDetail:
    masked = not any(role in viewer.roles for role in FULL_NUMBER_ROLES)
    approval = held.approval
    request = held.action.request
    arguments: dict[str, Any] = dict(request.arguments)
    if masked:
        arguments = {name: mask_value(value) for name, value in arguments.items()}
        approval = approval.model_copy(
            update={
                name: mask_text(text)
                for name in ("reason", "maker_comment", "checker_comment")
                if (text := getattr(approval, name)) is not None
            }
        )
    role, waiting_for = pending(held.approval, staff)
    return ApprovalDetail(
        approval=approval,
        call=HeldCall(
            tool_name=request.tool_name,
            task_type=request.task_type,
            agent_id=request.agent_id,
            session_id=request.session_id,
            customer_id=request.customer_scope,
            arguments=arguments,
            provenance_labels=request.provenance_labels,
            requested_at=request.requested_at,
        ),
        reason_codes=held.action.reason_codes,
        risk=held.action.risk,
        pending_role=role,
        pending_with=waiting_for,
        masked=masked,
        outcome_reason_codes=list(held.outcome_reason_codes),
    )


def _check_step(approval: ApprovalRequest, expected: ApprovalStatus) -> None:
    """Refuse a step the request is not waiting for, saying what it waits for."""
    status = approval.status
    if status is expected:
        return
    name = approval.approval_id
    if status is ApprovalStatus.EXPIRED:
        raise ServiceError(
            409, "request_expired", f"{name} lapsed before anyone decided it"
        )
    if not status.open:
        raise ServiceError(409, "already_settled", f"{name} is already {status.value}")
    if status is ApprovalStatus.PENDING_APPROVAL:
        message = f"{name} is waiting for an approval checker"
    else:
        message = f"{name} needs an approval maker's review first"
    raise ServiceError(409, "wrong_step", message)


def _same_outcome(
    approval: ApprovalRequest, closure: ApprovalClosure
) -> ApprovalRequest:
    if approval.outcome is closure.outcome:
        return approval
    outcome = approval.outcome.value if approval.outcome else "open"
    raise ServiceError(
        409,
        "already_closed",
        f"{approval.approval_id} was already closed as {outcome}",
    )


def _changed(approval: ApprovalRequest, **changes: Any) -> ApprovalRequest:
    """A copy with ``changes``, checked against every rule of ApprovalRequest."""
    return ApprovalRequest.model_validate({**approval.model_dump(), **changes})
