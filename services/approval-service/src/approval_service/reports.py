"""The approvals report analysts and administrators download, as CSV.

One row per held action, with every step and its time. Times are in UTC, written as
2027-01-15T09:00:00Z. A cell that a spreadsheet would read as a formula, because it
starts with =, +, -, @ or a tab, gets a leading apostrophe, so a comment typed by
staff can never run as one.
"""

import csv
import io
from collections.abc import Iterable
from datetime import UTC, datetime
from enum import Enum

from sentinel_contracts import ApprovalDetail

COLUMNS = (
    "approval_id",
    "status",
    "pending_with",
    "kind",
    "tool_name",
    "customer_id",
    "requested_by",
    "account_id",
    "amount",
    "transaction_id",
    "reason_codes",
    "risk_score",
    "risk_band",
    "reason",
    "created_at",
    "expires_at",
    "maker_id",
    "maker_decision",
    "maker_comment",
    "made_at",
    "checker_id",
    "checker_decision",
    "checker_comment",
    "checked_at",
    "outcome",
    "outcome_reason_codes",
    "closed_at",
)
_FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")


def approvals_csv(details: Iterable[ApprovalDetail]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(COLUMNS)
    for detail in details:
        writer.writerow([_cell(value) for value in _row(detail)])
    return buffer.getvalue()


def _row(detail: ApprovalDetail) -> tuple[object, ...]:
    approval = detail.approval
    arguments = detail.call.arguments
    risk = detail.risk
    return (
        approval.approval_id,
        approval.status,
        " ".join(detail.pending_with),
        approval.kind,
        approval.tool_name,
        approval.customer_id,
        approval.requested_by,
        arguments.get("account_id"),
        arguments.get("amount"),
        arguments.get("original_transaction_id", arguments.get("transaction_id")),
        " ".join(detail.reason_codes),
        risk.risk_score if risk is not None else None,
        risk.risk_band if risk is not None else None,
        approval.reason,
        approval.created_at,
        approval.expires_at,
        approval.maker_id,
        approval.maker_decision,
        approval.maker_comment,
        approval.made_at,
        approval.checker_id,
        approval.checker_decision,
        approval.checker_comment,
        approval.checked_at,
        approval.outcome,
        " ".join(detail.outcome_reason_codes),
        approval.closed_at,
    )


def _cell(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat().replace("+00:00", "Z")
    if isinstance(value, Enum):
        return str(value.value)
    text = str(value)
    if text.startswith(_FORMULA_STARTS):
        return "'" + text
    return text
