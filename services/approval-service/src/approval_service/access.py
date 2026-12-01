"""Which roles may do what. Roles are read from the store on every call, so a change
an administrator makes takes effect at once."""

from collections.abc import Sequence

from approval_service.errors import ServiceError
from sentinel_contracts import StaffMember, StaffRole

ROLE_NAMES = {
    StaffRole.APPROVAL_MAKER: "approval maker",
    StaffRole.APPROVAL_CHECKER: "approval checker",
    StaffRole.ANALYST: "analyst",
    StaffRole.ADMINISTRATOR: "administrator",
}
EVERY_ROLE = tuple(StaffRole)
"""Anyone with a role may look at requests and the lapse time."""
REPORT_ROLES = (StaffRole.ANALYST, StaffRole.ADMINISTRATOR)
ADMIN_ROLES = (StaffRole.ADMINISTRATOR,)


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
