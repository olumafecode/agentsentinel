"""The five members of staff created at setup, one for each role (US-03, US-35).

Their names are invented. Each one's first password comes from a setting,
STAFF_PASSWORD_<staff ID>, which tools/dev/make_env.py fills with a random value in
.env. Seeding never changes someone who already exists, so an administrator's later
changes are kept.
"""

from collections.abc import Mapping
from datetime import datetime
from typing import NamedTuple

from pydantic import TypeAdapter, ValidationError

from approval_service.config import STAFF_PASSWORD_PREFIX
from approval_service.passwords import hash_password
from approval_service.store import StaffRecord, Store
from sentinel_contracts import StaffMember, StaffRole
from sentinel_contracts.approvals import (
    MAX_PASSWORD_LENGTH,
    MIN_PASSWORD_LENGTH,
    Password,
)


class SeedStaff(NamedTuple):
    staff_id: str
    display_name: str
    roles: tuple[StaffRole, ...]


SEED_STAFF = (
    SeedStaff("USRRAPP001", "Morgan Hale", (StaffRole.APPROVAL_MAKER,)),
    SeedStaff("USRRAPP002", "Jordan Price", (StaffRole.APPROVAL_CHECKER,)),
    SeedStaff("USRRAV001", "Riley Chen", (StaffRole.ANALYST,)),
    SeedStaff("USRASA001", "Casey Brooks", (StaffRole.ADMINISTRATOR,)),
    SeedStaff("USRAUDIT001", "Skyler Grant", (StaffRole.AUDITOR,)),
)
_PASSWORD = TypeAdapter(Password)


def seed(
    store: Store,
    passwords: Mapping[str, str],
    *,
    now: datetime,
    require_all: bool = True,
) -> list[str]:
    """Create the seeded staff who do not exist yet and return their staff IDs.

    With ``require_all``, every one of them needs a password, even those who exist
    already, so a missing setting is noticed at once. Without it, those with no
    password are left out.
    """
    missing = [
        person.staff_id for person in SEED_STAFF if person.staff_id not in passwords
    ]
    if missing and require_all:
        names = ", ".join(STAFF_PASSWORD_PREFIX + staff_id for staff_id in missing)
        raise ValueError(f"set {names}")
    created = []
    for person in SEED_STAFF:
        password = passwords.get(person.staff_id)
        if password is None or store.get_staff(person.staff_id) is not None:
            continue
        try:
            _PASSWORD.validate_python(password)
        except ValidationError as exc:
            raise ValueError(
                f"{STAFF_PASSWORD_PREFIX}{person.staff_id} must be between "
                f"{MIN_PASSWORD_LENGTH} and {MAX_PASSWORD_LENGTH} characters long"
            ) from exc
        member = StaffMember(
            staff_id=person.staff_id,
            display_name=person.display_name,
            roles=list(person.roles),
            active=True,
            created_at=now,
        )
        if store.add_staff(StaffRecord(member, hash_password(password)), None):
            created.append(person.staff_id)
    return created
