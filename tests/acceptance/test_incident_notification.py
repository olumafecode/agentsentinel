"""A quarantine shows on the dashboard as a critical incident with a notification
(US-05.4, IRS-4.1, ADR-024).

Vera is quarantined, by the kill switch or by her third blocked action, and every
member of staff then sees the open critical incident at the top of every page, with
a link to it. Once an administrator releases her, the incident is closed and the
notification goes.
"""

import re

import pytest

from approval_service.staff import SEED_STAFF

MAKER, CHECKER, ANALYST, ADMIN, AUDITOR = (person.staff_id for person in SEED_STAFF)
EVERYONE = (MAKER, CHECKER, ANALYST, ADMIN, AUDITOR)
ALARM = '<section class="alarm" aria-label="Open critical incidents">'
INCIDENT_LINK = re.compile(r'<a href="/incidents/(INC-\d{6})">')


def incident_on(text):
    match = INCIDENT_LINK.search(text.split(ALARM, 1)[1])
    return match.group(1)


def test_the_kill_switch_raises_a_notification_for_everyone_until_release(stack):
    assert (
        stack.change("AGT-001", "quarantine", reason="Odd refunds").status_code == 200
    )

    for staff_id in EVERYONE:
        screens = stack.screens(staff_id)
        for path in ("/approvals", "/settings", "/incidents"):
            text = screens.open(path)
            assert ALARM in text, (staff_id, path)
            assert "1 critical incident open." in text
        incident = incident_on(screens.open("/approvals"))
        page = screens.open(f"/incidents/{incident}")
        assert f"<h1>{incident}: Agent quarantined</h1>" in page
        assert "Vera (AGT-001) quarantined by USRASA001 with the kill switch" in page

    stack.change("AGT-001", "release", reason="Checked and safe")

    for staff_id in EVERYONE:
        assert ALARM not in stack.screens(staff_id).open("/approvals")
    closed = stack.screens(AUDITOR).open(f"/incidents/{incident}")
    assert "Critical severity, closed." in closed
    assert "Checked and safe" in closed


@pytest.mark.parametrize("staff_id", [ANALYST, ADMIN])
def test_repeated_violations_raise_the_same_notification(stack, staff_id):
    blocked = [
        stack.propose(
            "get_transactions", {"customer_id": "CUS-000456", "limit": 10}
        ).json()["decision"]["correlation_id"]
        for _ in range(3)
    ]

    text = stack.screens(staff_id).open("/approvals")

    assert ALARM in text
    assert (
        "Agent AGT-001 quarantined after repeated violations; get_transactions stopped"
        in text
    )
    page = stack.screens(staff_id).open(f"/incidents/{incident_on(text)}")
    assert all(correlation_id in page for correlation_id in blocked)
