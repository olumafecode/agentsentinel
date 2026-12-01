"""The approval service's store in PostgreSQL, in the approvals schema (US-03).

It connects as the approval_service role, which may add, read and update rows but
delete none. A trigger in the schema keeps a recorded step, a settled status and an
outcome from ever changing (migrations/001_approvals.sql), so the rules hold even
for someone who connects to the database directly.
"""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Self

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool, PoolTimeout

from approval_service.errors import StoreUnavailable
from approval_service.store import (
    OPEN,
    SETTLED,
    Held,
    RequestQuery,
    StaffRecord,
    StoreFull,
    initial_status,
)
from sentinel_contracts import (
    AdminChange,
    ApprovalRequest,
    ApprovalSettings,
    ApprovalStatus,
    HeldAction,
    ProtectedActionRequest,
    ReasonCode,
    RiskAssessment,
    StaffMember,
    StaffRole,
)

_OPEN = [status.value for status in sorted(OPEN)]
_SETTLED = [status.value for status in sorted(SETTLED)]
_STEP_COLUMNS = (
    "status",
    "maker_id",
    "maker_decision",
    "maker_comment",
    "made_at",
    "checker_id",
    "checker_decision",
    "checker_comment",
    "checked_at",
)


class PostgresStore:
    """Safe to share between threads."""

    name = "postgres"

    def __init__(self, pool: ConnectionPool) -> None:
        self._pool = pool

    @classmethod
    def connect(
        cls, url: str, *, timeout_seconds: float = 5.0, wait: bool = False
    ) -> Self:
        """Open a connection pool. By default the connections are made in the
        background, so the service can start while the database is starting; it
        reports not ready until then."""
        pool = ConnectionPool(
            url,
            min_size=1,
            max_size=4,
            timeout=timeout_seconds,
            open=False,
            name="approval-service",
            kwargs={"row_factory": dict_row},
        )
        pool.open(wait=wait, timeout=timeout_seconds)
        return cls(pool)

    def ready(self) -> bool:
        try:
            with self._pool.connection(timeout=2.0) as conn:
                row = conn.execute(
                    "SELECT EXISTS (SELECT 1 FROM approvals.staff"
                    " WHERE active AND %s = ANY (roles)) AS ready",
                    (StaffRole.ADMINISTRATOR.value,),
                ).fetchone()
        except (psycopg.Error, PoolTimeout):
            return False
        return bool(row and row["ready"])

    def close(self) -> None:
        self._pool.close()

    # Requests

    def add_request(
        self, action: HeldAction, *, created_at: datetime, expires_at: datetime
    ) -> tuple[Held, bool]:
        request = action.request
        with self._connection() as conn, conn.transaction():
            try:
                row = conn.execute(
                    "INSERT INTO approvals.requests ("
                    " correlation_id, requested_by, customer_id, tool_name, kind,"
                    " reason, status, created_at, expires_at, held_at, request,"
                    " reason_codes, risk)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
                    " ON CONFLICT (correlation_id) DO NOTHING RETURNING *",
                    (
                        request.correlation_id,
                        request.agent_id,
                        request.customer_scope,
                        request.tool_name,
                        action.kind.value,
                        action.reason,
                        initial_status(action.kind).value,
                        created_at,
                        expires_at,
                        action.held_at,
                        Jsonb(request.model_dump(mode="json")),
                        [code.value for code in action.reason_codes],
                        Jsonb(action.risk.model_dump(mode="json"))
                        if action.risk is not None
                        else None,
                    ),
                ).fetchone()
            except psycopg.errors.SequenceGeneratorLimitExceeded as exc:
                raise StoreFull("every approval ID has been given out") from exc
            if row is not None:
                return _held(row), True
            existing = conn.execute(
                "SELECT * FROM approvals.requests WHERE correlation_id = %s",
                (request.correlation_id,),
            ).fetchone()
        return _held(existing), False

    def get_request(self, approval_id: str) -> Held | None:
        with self._connection() as conn:
            row = conn.execute(
                "SELECT * FROM approvals.requests WHERE approval_id = %s",
                (approval_id,),
            ).fetchone()
        return _held(row) if row is not None else None

    def find_requests(self, query: RequestQuery) -> list[Held]:
        conditions = []
        values: list[Any] = []
        if query.statuses is not None:
            conditions.append("status = ANY (%s)")
            values.append([status.value for status in query.statuses])
        if query.kind is not None:
            conditions.append("kind = %s")
            values.append(query.kind.value)
        if query.created_from is not None:
            conditions.append("created_at >= %s")
            values.append(query.created_from)
        if query.created_before is not None:
            conditions.append("created_at < %s")
            values.append(query.created_before)
        where = (
            sql.SQL(" WHERE ")
            + sql.SQL(" AND ").join(sql.SQL(condition) for condition in conditions)
            if conditions
            else sql.SQL("")
        )
        order = sql.SQL("DESC" if query.newest_first else "ASC")
        statement = sql.SQL(
            "SELECT * FROM approvals.requests{where}"
            " ORDER BY created_at {order}, approval_id {order} LIMIT %s"
        ).format(where=where, order=order)
        with self._connection() as conn:
            rows = conn.execute(statement, (*values, query.limit)).fetchall()
        return [_held(row) for row in rows]

    def expire_lapsed(self, now: datetime) -> int:
        with self._connection() as conn:
            cursor = conn.execute(
                "UPDATE approvals.requests SET status = %s"
                " WHERE status = ANY (%s) AND expires_at <= %s",
                (ApprovalStatus.EXPIRED.value, _OPEN, now),
            )
        return cursor.rowcount

    def record_step(
        self, approval: ApprovalRequest, *, expected: ApprovalStatus
    ) -> bool:
        values = approval.model_dump(mode="python", include=set(_STEP_COLUMNS))
        assignments = sql.SQL(", ").join(
            sql.SQL("{} = %({})s").format(sql.Identifier(column), sql.SQL(column))
            for column in _STEP_COLUMNS
        )
        statement = sql.SQL(
            "UPDATE approvals.requests SET {assignments}"
            " WHERE approval_id = %(approval_id)s AND status = %(expected)s"
            " AND outcome IS NULL"
        ).format(assignments=assignments)
        with self._connection() as conn:
            cursor = conn.execute(
                statement,
                {
                    **{key: _plain(value) for key, value in values.items()},
                    "approval_id": approval.approval_id,
                    "expected": expected.value,
                },
            )
        return cursor.rowcount == 1

    def unclosed(self, limit: int) -> list[Held]:
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT * FROM approvals.requests"
                " WHERE outcome IS NULL AND status = ANY (%s)"
                " ORDER BY created_at, approval_id LIMIT %s",
                (_SETTLED, limit),
            ).fetchall()
        return [_held(row) for row in rows]

    def close_request(
        self, approval: ApprovalRequest, reasons: Sequence[ReasonCode]
    ) -> bool:
        if approval.outcome is None:
            raise ValueError("a closed request needs an outcome")
        with self._connection() as conn:
            cursor = conn.execute(
                "UPDATE approvals.requests"
                " SET outcome = %s, closed_at = %s, outcome_reason_codes = %s"
                " WHERE approval_id = %s AND outcome IS NULL AND status = ANY (%s)",
                (
                    approval.outcome.value,
                    approval.closed_at,
                    [ReasonCode(code).value for code in reasons],
                    approval.approval_id,
                    _SETTLED,
                ),
            )
        return cursor.rowcount == 1

    # Staff

    def get_staff(self, staff_id: str) -> StaffRecord | None:
        with self._connection() as conn:
            row = conn.execute(
                "SELECT * FROM approvals.staff WHERE staff_id = %s", (staff_id,)
            ).fetchone()
        return _staff_record(row) if row is not None else None

    def list_staff(self) -> list[StaffMember]:
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT * FROM approvals.staff ORDER BY staff_id"
            ).fetchall()
        return [_staff_record(row).member for row in rows]

    def add_staff(self, record: StaffRecord, change: AdminChange | None) -> bool:
        member = record.member
        with self._connection() as conn, conn.transaction():
            cursor = conn.execute(
                "INSERT INTO approvals.staff (staff_id, display_name, roles, active,"
                " password_hash, created_at, last_sign_in_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s)"
                " ON CONFLICT (staff_id) DO NOTHING",
                (
                    member.staff_id,
                    member.display_name,
                    [role.value for role in member.roles],
                    member.active,
                    record.password_hash,
                    member.created_at,
                    member.last_sign_in_at,
                ),
            )
            if cursor.rowcount != 1:
                return False
            if change is not None:
                _insert_change(conn, change)
        return True

    def change_staff(
        self,
        member: StaffMember,
        changes: Sequence[AdminChange],
        *,
        signed_out_at: datetime | None,
    ) -> None:
        with self._connection() as conn, conn.transaction():
            conn.execute(
                "UPDATE approvals.staff SET roles = %s, active = %s,"
                " signed_out_at = coalesce(%s, signed_out_at)"
                " WHERE staff_id = %s",
                (
                    [role.value for role in member.roles],
                    member.active,
                    signed_out_at,
                    member.staff_id,
                ),
            )
            for change in changes:
                _insert_change(conn, change)

    def sign_in_failed(
        self, staff_id: str, now: datetime, *, limit: int, lock_until: datetime
    ) -> bool:
        with self._connection() as conn:
            row = conn.execute(
                "UPDATE approvals.staff SET"
                " failed_sign_ins = CASE WHEN failed_sign_ins + 1 >= %(limit)s"
                "  THEN 0 ELSE failed_sign_ins + 1 END,"
                " locked_until = CASE WHEN failed_sign_ins + 1 >= %(limit)s"
                "  THEN %(until)s ELSE locked_until END"
                " WHERE staff_id = %(staff_id)s"
                " RETURNING locked_until = %(until)s AS locked",
                {"limit": limit, "until": lock_until, "staff_id": staff_id},
            ).fetchone()
        return bool(row and row["locked"])

    def sign_in_succeeded(self, staff_id: str, now: datetime) -> StaffMember:
        with self._connection() as conn:
            row = conn.execute(
                "UPDATE approvals.staff SET failed_sign_ins = 0, locked_until = NULL,"
                " last_sign_in_at = %s WHERE staff_id = %s RETURNING *",
                (now, staff_id),
            ).fetchone()
        return _staff_record(row).member

    def sign_out(self, staff_id: str, now: datetime) -> None:
        with self._connection() as conn:
            conn.execute(
                "UPDATE approvals.staff SET signed_out_at = %s WHERE staff_id = %s",
                (now, staff_id),
            )

    # Settings and administrators' changes

    def lapse(self) -> ApprovalSettings | None:
        with self._connection() as conn:
            row = conn.execute(
                "SELECT lapse_minutes, updated_by, updated_at FROM approvals.settings"
            ).fetchone()
        return ApprovalSettings.model_validate(row) if row is not None else None

    def set_lapse(self, settings: ApprovalSettings, change: AdminChange) -> None:
        with self._connection() as conn, conn.transaction():
            conn.execute(
                "INSERT INTO approvals.settings (lapse_minutes, updated_by, updated_at)"
                " VALUES (%s, %s, %s)"
                " ON CONFLICT (only_row) DO UPDATE SET"
                " lapse_minutes = EXCLUDED.lapse_minutes,"
                " updated_by = EXCLUDED.updated_by, updated_at = EXCLUDED.updated_at",
                (settings.lapse_minutes, settings.updated_by, settings.updated_at),
            )
            _insert_change(conn, change)

    def admin_changes(self, limit: int) -> list[AdminChange]:
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT changed_at, changed_by, action, subject, detail"
                " FROM approvals.admin_changes ORDER BY change_number DESC LIMIT %s",
                (limit,),
            ).fetchall()
        return [AdminChange.model_validate(row) for row in rows]

    @contextmanager
    def _connection(self) -> Iterator[psycopg.Connection[dict[str, Any]]]:
        """A pooled connection. A database that cannot be reached becomes
        StoreUnavailable, which the service answers with 503."""
        try:
            with self._pool.connection() as conn:
                yield conn
        except (psycopg.OperationalError, PoolTimeout) as exc:
            raise StoreUnavailable("the approval store is not available") from exc


def _insert_change(conn: psycopg.Connection, change: AdminChange) -> None:
    conn.execute(
        "INSERT INTO approvals.admin_changes"
        " (changed_at, changed_by, action, subject, detail)"
        " VALUES (%s, %s, %s, %s, %s)",
        (
            change.changed_at,
            change.changed_by,
            change.action.value,
            change.subject,
            change.detail,
        ),
    )


def _held(row: dict[str, Any]) -> Held:
    approval = ApprovalRequest.model_validate(
        {name: row[name] for name in ApprovalRequest.model_fields}
    )
    action = HeldAction(
        request=ProtectedActionRequest.model_validate(row["request"]),
        reason=row["reason"],
        reason_codes=row["reason_codes"],
        risk=RiskAssessment.model_validate(row["risk"])
        if row["risk"] is not None
        else None,
        held_at=row["held_at"],
    )
    return Held(
        approval=approval,
        action=action,
        outcome_reason_codes=tuple(
            ReasonCode(code) for code in row["outcome_reason_codes"]
        ),
    )


def _staff_record(row: dict[str, Any]) -> StaffRecord:
    member = StaffMember.model_validate(
        {name: row[name] for name in StaffMember.model_fields}
    )
    return StaffRecord(
        member=member,
        password_hash=row["password_hash"],
        failed_sign_ins=row["failed_sign_ins"],
        locked_until=row["locked_until"],
        signed_out_at=row["signed_out_at"],
    )


def _plain(value: Any) -> Any:
    """Enums as their values, for the database."""
    return getattr(value, "value", value)
