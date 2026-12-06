"""Staff sign-in and the administrator's management of staff.

Only staff an administrator created, or the five seeded at setup, can sign in, with
their staff ID and password. Five wrong passwords in a row lock the account for 15
minutes. A wrong staff ID and a wrong password get the same answer, in about the
same time, so the answer does not reveal which staff IDs exist. An administrator can
create staff, change their roles and disable or enable them, but never their own
account; every such change is logged. Administrators and auditors can read the staff
list and the log; an auditor changes nobody (ADR-023).
"""

import logging
import math
from datetime import timedelta

from approval_service.access import ADMIN_ROLES, RECORD_ROLES, require, role_list
from approval_service.errors import ServiceError
from approval_service.passwords import hash_password, verify_nobody, verify_password
from approval_service.store import Clock, StaffRecord, Store, utc_now
from approval_service.tokens import issue_staff_token, verify_staff_token
from sentinel_contracts import (
    AdminAction,
    AdminChange,
    NewStaffMember,
    SignedIn,
    SignIn,
    StaffChange,
    StaffMember,
)
from sentinel_contracts.signing import TokenError, load_key

MAX_FAILED_SIGN_INS = 5
LOCK_DURATION = timedelta(minutes=15)
MAX_CHANGES_LISTED = 1000
BEARER = {"WWW-Authenticate": "Bearer"}

log = logging.getLogger("approval_service")


class StaffAccounts:
    def __init__(self, store: Store, *, token_key: str, clock: Clock = utc_now) -> None:
        self._store = store
        self._key = load_key(token_key)
        self._clock = clock

    def sign_in(self, credentials: SignIn) -> SignedIn:
        now = self._clock()
        staff_id = credentials.staff_id.strip().upper()
        record = self._store.get_staff(staff_id)
        if record is None:
            verify_nobody(credentials.password)
            log.warning("refused a sign-in for an unknown staff ID")
            raise _wrong_credentials()
        if record.locked_until is not None and now < record.locked_until:
            raise _locked(record.locked_until - now)
        if not verify_password(credentials.password, record.password_hash):
            locked = self._store.sign_in_failed(
                staff_id,
                now,
                limit=MAX_FAILED_SIGN_INS,
                lock_until=now + LOCK_DURATION,
            )
            log.warning("refused a sign-in for %s: wrong password", staff_id)
            if locked:
                log.warning(
                    "locked %s after %d wrong passwords", staff_id, MAX_FAILED_SIGN_INS
                )
                raise _locked(LOCK_DURATION)
            raise _wrong_credentials()
        if not record.member.active:
            raise ServiceError(
                403,
                "account_disabled",
                "this account is disabled; ask an administrator",
            )
        member = self._store.sign_in_succeeded(staff_id, now)
        token, claims = issue_staff_token(key=self._key, staff_id=staff_id, now=now)
        log.info("%s signed in", staff_id)
        return SignedIn(token=token, staff=member, expires_at=claims.expires_at)

    def authenticate(self, token: str | None) -> StaffMember:
        """The member of staff a bearer token belongs to, if they may still act."""
        if not token:
            raise ServiceError(
                401, "missing_staff_token", "sign in to get a staff token", BEARER
            )
        try:
            claims = verify_staff_token(token, key=self._key, now=self._clock())
        except TokenError as exc:
            raise ServiceError(401, exc.code, str(exc), BEARER) from exc
        record = self._store.get_staff(claims.staff_id)
        if record is None or not record.member.active:
            raise ServiceError(
                401,
                "staff_token_revoked",
                "this account is disabled or no longer exists",
                BEARER,
            )
        if (
            record.signed_out_at is not None
            and claims.issued_at <= record.signed_out_at
        ):
            raise ServiceError(
                401,
                "staff_token_revoked",
                "this token was signed out; sign in again",
                BEARER,
            )
        return record.member

    def sign_out(self, member: StaffMember) -> None:
        """Every token issued to ``member`` until now stops working."""
        self._store.sign_out(member.staff_id, self._clock())
        log.info("%s signed out", member.staff_id)

    def members(self, viewer: StaffMember) -> list[StaffMember]:
        require(viewer, RECORD_ROLES)
        return self._store.list_staff()

    def create(self, admin: StaffMember, new: NewStaffMember) -> StaffMember:
        require(admin, ADMIN_ROLES)
        now = self._clock()
        member = StaffMember(
            staff_id=new.staff_id,
            display_name=new.display_name,
            roles=new.roles,
            active=True,
            created_at=now,
        )
        change = AdminChange(
            changed_at=now,
            changed_by=admin.staff_id,
            action=AdminAction.CREATED_STAFF,
            subject=new.staff_id,
            detail=(
                f"Created {new.staff_id} ({new.display_name}) with the roles: "
                f"{role_list(new.roles)}."
            ),
        )
        record = StaffRecord(member=member, password_hash=hash_password(new.password))
        if not self._store.add_staff(record, change):
            raise ServiceError(
                409,
                "staff_exists",
                f"there is already a member of staff {new.staff_id}",
            )
        log.info("%s created %s", admin.staff_id, new.staff_id)
        return member

    def change(
        self, admin: StaffMember, staff_id: str, change: StaffChange
    ) -> StaffMember:
        require(admin, ADMIN_ROLES)
        if staff_id == admin.staff_id:
            raise ServiceError(
                403,
                "own_account",
                "you cannot change your own account; ask another administrator",
            )
        record = self._store.get_staff(staff_id)
        if record is None:
            raise ServiceError(
                404, "not_found", f"there is no member of staff {staff_id}"
            )
        now = self._clock()
        member = record.member
        changes: list[AdminChange] = []
        signed_out_at = None
        if change.roles is not None and set(change.roles) != set(member.roles):
            changes.append(
                AdminChange(
                    changed_at=now,
                    changed_by=admin.staff_id,
                    action=AdminAction.CHANGED_ROLES,
                    subject=staff_id,
                    detail=(
                        f"Changed the roles of {staff_id} from "
                        f"{role_list(member.roles)} to {role_list(change.roles)}."
                    ),
                )
            )
            member = member.model_copy(update={"roles": change.roles})
        if change.active is not None and change.active != member.active:
            action = (
                AdminAction.ENABLED_STAFF
                if change.active
                else AdminAction.DISABLED_STAFF
            )
            verb = "Enabled" if change.active else "Disabled"
            changes.append(
                AdminChange(
                    changed_at=now,
                    changed_by=admin.staff_id,
                    action=action,
                    subject=staff_id,
                    detail=f"{verb} the account of {staff_id}.",
                )
            )
            member = member.model_copy(update={"active": change.active})
            if not change.active:
                signed_out_at = now
        if changes:
            member = StaffMember.model_validate(member.model_dump())
            self._store.change_staff(member, changes, signed_out_at=signed_out_at)
            log.info(
                "%s changed %s: %s",
                admin.staff_id,
                staff_id,
                [c.action.value for c in changes],
            )
        return member

    def changes(self, viewer: StaffMember, limit: int) -> list[AdminChange]:
        require(viewer, RECORD_ROLES)
        return self._store.admin_changes(min(limit, MAX_CHANGES_LISTED))


def _wrong_credentials() -> ServiceError:
    return ServiceError(401, "sign_in_failed", "the staff ID or the password is wrong")


def _locked(remaining: timedelta) -> ServiceError:
    minutes = max(1, math.ceil(remaining.total_seconds() / 60))
    return ServiceError(
        429,
        "account_locked",
        f"too many wrong passwords; try again in {minutes} minute"
        + ("" if minutes == 1 else "s"),
        {"Retry-After": str(max(1, math.ceil(remaining.total_seconds())))},
    )
