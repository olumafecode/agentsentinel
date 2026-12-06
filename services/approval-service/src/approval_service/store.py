"""Where the approval service keeps requests, staff, the lapse time and the log of
administrators' changes.

Two stores keep the same promises: MemoryStore, for tests and a quick look without a
database, and PostgresStore (approval_service.postgres), which the stack uses. The
rules about who may do what live in the desk and the accounts, not here. A store only
refuses a change that would overwrite another one: a step is recorded only while the
request still has the status the caller saw, and a request is closed only once.
"""

import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Protocol

from sentinel_contracts import (
    AdminChange,
    ApprovalKind,
    ApprovalRequest,
    ApprovalSettings,
    ApprovalStatus,
    HeldAction,
    ReasonCode,
    StaffMember,
    StaffRole,
)

OPEN = frozenset(status for status in ApprovalStatus if status.open)
SETTLED = frozenset(status for status in ApprovalStatus if not status.open)
MAX_APPROVAL_NUMBER = 999_999


class StoreFull(RuntimeError):
    """Every approval ID, APR-000001 to APR-999999, has been given out."""


Clock = Callable[[], datetime]


def utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class Held:
    """An approval request with the held action it is about."""

    approval: ApprovalRequest
    action: HeldAction
    outcome_reason_codes: tuple[ReasonCode, ...] = ()


@dataclass(frozen=True)
class StaffRecord:
    """A member of staff as the service keeps them, password hash included."""

    member: StaffMember
    password_hash: str = field(repr=False)
    failed_sign_ins: int = 0
    locked_until: datetime | None = None
    signed_out_at: datetime | None = None
    """Tokens issued up to this moment are no longer accepted."""


@dataclass(frozen=True)
class RequestQuery:
    statuses: frozenset[ApprovalStatus] | None = None
    """None for every status."""
    kind: ApprovalKind | None = None
    created_from: datetime | None = None
    created_before: datetime | None = None
    newest_first: bool = True
    limit: int = 100


class Store(Protocol):
    name: str
    """memory or postgres, as /readyz reports it."""

    def ready(self) -> bool:
        """True when the store answers and has an active administrator."""
        ...

    def close(self) -> None: ...

    def add_request(
        self, action: HeldAction, *, created_at: datetime, expires_at: datetime
    ) -> tuple[Held, bool]:
        """Store a new request under the next approval ID, or return the one already
        stored for the same correlation ID. The flag is True for a new request."""
        ...

    def get_request(self, approval_id: str) -> Held | None: ...

    def find_requests(self, query: RequestQuery) -> list[Held]: ...

    def expire_lapsed(self, now: datetime) -> int:
        """Mark every open request whose time is up as expired; return how many."""
        ...

    def record_step(
        self, approval: ApprovalRequest, *, expected: ApprovalStatus
    ) -> bool:
        """Save a maker's or a checker's step, only while the stored request still
        has the status ``expected``. False when it no longer has."""
        ...

    def unclosed(self, limit: int) -> list[Held]:
        """Settled requests the gateway has not acted on yet, oldest first."""
        ...

    def close_request(
        self, approval: ApprovalRequest, reasons: Sequence[ReasonCode]
    ) -> bool:
        """Save the gateway's outcome, only if none is saved yet."""
        ...

    def get_staff(self, staff_id: str) -> StaffRecord | None: ...

    def list_staff(self) -> list[StaffMember]:
        """Every member of staff, by staff ID."""
        ...

    def add_staff(self, record: StaffRecord, change: AdminChange | None) -> bool:
        """Add a member of staff and, in the same transaction, the administrator's
        change that created them. False when the staff ID is taken."""
        ...

    def change_staff(
        self,
        member: StaffMember,
        changes: Sequence[AdminChange],
        *,
        signed_out_at: datetime | None,
    ) -> None:
        """Save new roles or a new active flag together with the changes made. With
        ``signed_out_at``, tokens issued up to then stop working."""
        ...

    def sign_in_failed(
        self, staff_id: str, now: datetime, *, limit: int, lock_until: datetime
    ) -> bool:
        """Count a failed sign-in. At the ``limit``-th failure in a row the account is
        locked until ``lock_until`` and the count starts again; returns True then."""
        ...

    def sign_in_succeeded(self, staff_id: str, now: datetime) -> StaffMember:
        """Clear the failures and the lock and record the time of the sign-in."""
        ...

    def sign_out(self, staff_id: str, now: datetime) -> None: ...

    def lapse(self) -> ApprovalSettings | None:
        """The lapse time an administrator or an auditor set, or None if nobody has."""
        ...

    def set_lapse(self, settings: ApprovalSettings, change: AdminChange) -> None: ...

    def admin_changes(self, limit: int) -> list[AdminChange]:
        """Administrators' changes, newest first."""
        ...


class MemoryStore:
    """Everything in memory, for tests and for running without a database. Safe to
    use from the server's worker threads."""

    name = "memory"

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._requests: dict[str, Held] = {}
        self._by_correlation: dict[str, str] = {}
        self._staff: dict[str, StaffRecord] = {}
        self._lapse: ApprovalSettings | None = None
        self._changes: list[AdminChange] = []
        self._last_number = 0

    def ready(self) -> bool:
        with self._lock:
            return any(
                record.member.active and StaffRole.ADMINISTRATOR in record.member.roles
                for record in self._staff.values()
            )

    def close(self) -> None:
        pass

    def add_request(
        self, action: HeldAction, *, created_at: datetime, expires_at: datetime
    ) -> tuple[Held, bool]:
        with self._lock:
            existing = self._by_correlation.get(action.request.correlation_id)
            if existing is not None:
                return self._requests[existing], False
            if self._last_number >= MAX_APPROVAL_NUMBER:
                raise StoreFull("every approval ID has been given out")
            self._last_number += 1
            approval_id = f"APR-{self._last_number:06d}"
            request = action.request
            approval = ApprovalRequest(
                approval_id=approval_id,
                correlation_id=request.correlation_id,
                requested_by=request.agent_id,
                customer_id=request.customer_scope,
                tool_name=request.tool_name,
                kind=action.kind,
                reason=action.reason,
                status=initial_status(action.kind),
                created_at=created_at,
                expires_at=expires_at,
            )
            held = Held(approval=approval, action=action)
            self._requests[approval_id] = held
            self._by_correlation[request.correlation_id] = approval_id
            return held, True

    def get_request(self, approval_id: str) -> Held | None:
        with self._lock:
            return self._requests.get(approval_id)

    def find_requests(self, query: RequestQuery) -> list[Held]:
        with self._lock:
            found = [
                held
                for held in self._requests.values()
                if _matches(held.approval, query)
            ]
        found.sort(key=_creation_order, reverse=query.newest_first)
        return found[: query.limit]

    def expire_lapsed(self, now: datetime) -> int:
        with self._lock:
            lapsed = [
                held for held in self._requests.values() if held.approval.lapsed(now)
            ]
            for held in lapsed:
                expired = held.approval.model_copy(
                    update={"status": ApprovalStatus.EXPIRED}
                )
                self._requests[expired.approval_id] = replace(held, approval=expired)
            return len(lapsed)

    def record_step(
        self, approval: ApprovalRequest, *, expected: ApprovalStatus
    ) -> bool:
        with self._lock:
            held = self._requests.get(approval.approval_id)
            if (
                held is None
                or held.approval.status is not expected
                or held.approval.outcome is not None
            ):
                return False
            self._requests[approval.approval_id] = replace(held, approval=approval)
            return True

    def unclosed(self, limit: int) -> list[Held]:
        with self._lock:
            found = [
                held
                for held in self._requests.values()
                if held.approval.status in SETTLED and held.approval.outcome is None
            ]
        found.sort(key=_creation_order)
        return found[:limit]

    def close_request(
        self, approval: ApprovalRequest, reasons: Sequence[ReasonCode]
    ) -> bool:
        with self._lock:
            held = self._requests.get(approval.approval_id)
            if (
                held is None
                or held.approval.status not in SETTLED
                or held.approval.outcome is not None
            ):
                return False
            self._requests[approval.approval_id] = replace(
                held,
                approval=approval,
                outcome_reason_codes=tuple(ReasonCode(code) for code in reasons),
            )
            return True

    def get_staff(self, staff_id: str) -> StaffRecord | None:
        with self._lock:
            return self._staff.get(staff_id)

    def list_staff(self) -> list[StaffMember]:
        with self._lock:
            return [self._staff[key].member for key in sorted(self._staff)]

    def add_staff(self, record: StaffRecord, change: AdminChange | None) -> bool:
        with self._lock:
            if record.member.staff_id in self._staff:
                return False
            self._staff[record.member.staff_id] = record
            if change is not None:
                self._changes.append(change)
            return True

    def change_staff(
        self,
        member: StaffMember,
        changes: Sequence[AdminChange],
        *,
        signed_out_at: datetime | None,
    ) -> None:
        with self._lock:
            record = self._staff[member.staff_id]
            self._staff[member.staff_id] = replace(
                record,
                member=member,
                signed_out_at=signed_out_at or record.signed_out_at,
            )
            self._changes.extend(changes)

    def sign_in_failed(
        self, staff_id: str, now: datetime, *, limit: int, lock_until: datetime
    ) -> bool:
        with self._lock:
            record = self._staff[staff_id]
            failures = record.failed_sign_ins + 1
            locked = failures >= limit
            self._staff[staff_id] = replace(
                record,
                failed_sign_ins=0 if locked else failures,
                locked_until=lock_until if locked else record.locked_until,
            )
            return locked

    def sign_in_succeeded(self, staff_id: str, now: datetime) -> StaffMember:
        with self._lock:
            record = self._staff[staff_id]
            member = record.member.model_copy(update={"last_sign_in_at": now})
            self._staff[staff_id] = replace(
                record, member=member, failed_sign_ins=0, locked_until=None
            )
            return member

    def sign_out(self, staff_id: str, now: datetime) -> None:
        with self._lock:
            record = self._staff[staff_id]
            self._staff[staff_id] = replace(record, signed_out_at=now)

    def lapse(self) -> ApprovalSettings | None:
        with self._lock:
            return self._lapse

    def set_lapse(self, settings: ApprovalSettings, change: AdminChange) -> None:
        with self._lock:
            self._lapse = settings
            self._changes.append(change)

    def admin_changes(self, limit: int) -> list[AdminChange]:
        with self._lock:
            return list(reversed(self._changes))[:limit]


def initial_status(kind: ApprovalKind) -> ApprovalStatus:
    """A refund waits for a maker first; anything else goes straight to a checker."""
    if kind is ApprovalKind.REFUND:
        return ApprovalStatus.PENDING_REVIEW
    return ApprovalStatus.PENDING_APPROVAL


def _matches(approval: ApprovalRequest, query: RequestQuery) -> bool:
    return (
        (query.statuses is None or approval.status in query.statuses)
        and (query.kind is None or approval.kind is query.kind)
        and (query.created_from is None or approval.created_at >= query.created_from)
        and (query.created_before is None or approval.created_at < query.created_before)
    )


def _creation_order(held: Held) -> tuple[datetime, str]:
    return held.approval.created_at, held.approval.approval_id
