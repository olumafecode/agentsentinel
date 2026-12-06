"""Which roles may do what (ADR-020, ADR-023). Roles are read from the store on every
call, so a change an administrator makes takes effect at once."""

from collections.abc import Sequence

from approval_service.errors import ServiceError
from sentinel_contracts import StaffMember, StaffRole

ROLE_NAMES = {
    StaffRole.APPROVAL_MAKER: "approval maker",
    StaffRole.APPROVAL_CHECKER: "approval checker",
    StaffRole.ANALYST: "analyst",
    StaffRole.ADMINISTRATOR: "administrator",
    StaffRole.AUDITOR: "auditor",
}
EVERY_ROLE = tuple(StaffRole)
"""Anyone with a role may look at requests and the lapse time."""
REPORT_ROLES = (StaffRole.ANALYST, StaffRole.ADMINISTRATOR, StaffRole.AUDITOR)
RECORD_ROLES = (StaffRole.ADMINISTRATOR, StaffRole.AUDITOR)
"""May read the staff list and the change log."""
FULL_NUMBER_ROLES = (StaffRole.ADMINISTRATOR, StaffRole.AUDITOR)
"""See account, transaction and dispute numbers in full; everyone else sees the last
four digits."""
LAPSE_ROLES = (StaffRole.ADMINISTRATOR, StaffRole.AUDITOR)
"""May change the lapse time (RAP-4.4)."""
ADMIN_ROLES = (StaffRole.ADMINISTRATOR,)
"""May create staff, change their roles and disable or enable them."""


def require(member: StaffMember, roles: Sequence[StaffRole]) -> None:
    """Refuse with 403 unless ``member`` holds one of ``roles``."""
    if any(role in member.roles for role in roles):
        return
    if not member.roles:
        message = "your account has no role yet; ask an administrator for one"
    else:
        names = " or ".join(ROLE_NAMES[role] for role in roles)
        message = f"this needs the {names} role"
    raise ServiceError(403, "role_required", message)


def role_list(roles: Sequence[StaffRole]) -> str:
    """Roles as words for a log line, such as "approval maker, analyst"."""
    return ", ".join(ROLE_NAMES[role] for role in roles) or "no role"
