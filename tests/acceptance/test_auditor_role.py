"""The auditor reviews a decided refund without an administrator's rights (US-35, UC-09).

Criterion 1: the auditor opens the request, its decisions, the audit trail, the change
log, the staff list and the report, with account and transaction numbers in full.
Criterion 2: the auditor changes the lapse time, and the change log names them.
Criterion 3: the auditor cannot create staff, change roles, disable an account or
decide a held action, and nothing changes when they try. Quarantining and releasing
an agent come with US-05, whose tests add the auditor's refusal.
"""

from approval_service.staff import SEED_STAFF

MAKER, CHECKER, ANALYST, ADMIN, AUDITOR = (person.staff_id for person in SEED_STAFF)


def decided_refund(stack):
    """A refund held by AT-05's limit, decided by both people and paid."""
    decision = stack.refund("750.00")["decision"]
    assert decision["decision"] == "HUMAN_REVIEW", decision
    approval_id, correlation_id = decision["approval_id"], decision["correlation_id"]
    page = f"/approvals/{approval_id}"
    stack.screens(MAKER).submit(
        page,
        f"{page}/review",
        {"decision": "proceed", "comment": "Order not delivered."},
    )
    stack.screens(CHECKER).submit(
        page, f"{page}/decision", {"decision": "approve", "comment": "Amount matches."}
    )
    assert stack.settle() == 1
    return approval_id, correlation_id


def test_the_auditor_sees_every_record_in_full(stack):
    approval_id, correlation_id = decided_refund(stack)
    auditor = stack.screens(AUDITOR)

    request = auditor.open(f"/approvals/{approval_id}")
    assert "ACC-00000123" in request
    assert "TXN-0000004567" in request
    assert "Order not delivered." in request
    assert "Amount matches." in request
    assert "Outcome: <strong>Sent to the bank</strong>" in request
    trail = auditor.open(f"/admin/audit?correlation_id={correlation_id}")
    for step in ("Held for approval", "Approval settled", "Sent to the bank"):
        assert step in trail
    assert "Skyler Grant" in auditor.open("/admin/staff")
    assert "<h1>Change log</h1>" in auditor.open("/admin/changes")
    report = auditor.client.get("/reports/approvals.csv")
    assert report.status_code == 200
    assert "ACC-00000123" in report.text


def test_the_auditor_sets_the_lapse_time_under_their_own_staff_id(stack):
    auditor = stack.screens(AUDITOR)

    saved = auditor.submit("/settings", "/settings", {"lapse_minutes": "30"})

    assert saved.status_code == 303
    assert "Set by USRAUDIT001 on" in stack.screens(ANALYST).open("/settings")
    log = stack.screens(ADMIN).open("/admin/changes")
    assert "<td>USRAUDIT001</td>" in log
    assert "Changed the lapse time from" in log


def test_the_auditor_changes_no_one_and_decides_nothing(stack):
    decision = stack.refund("750.00")["decision"]
    page = f"/approvals/{decision['approval_id']}"
    auditor = stack.screens(AUDITOR)
    staff_before = stack.screens(ADMIN).open("/admin/staff")

    refused = [
        auditor.submit(
            page, f"{page}/review", {"decision": "proceed", "comment": "No."}
        ),
        auditor.submit(
            "/admin/staff",
            "/admin/staff",
            {
                "staff_id": "USRRAV009",
                "display_name": "Nobody",
                "roles": ["administrator"],
                "password": "first-password-1",
            },
        ),
        auditor.submit(
            "/admin/staff", f"/admin/staff/{MAKER}", {"change": "roles", "roles": []}
        ),
        auditor.submit("/admin/staff", f"/admin/staff/{MAKER}", {"change": "disable"}),
    ]

    assert [response.status_code for response in refused] == [403, 403, 403, 403]
    assert "Waiting for an approval maker" in auditor.open(page)
    assert stack.screens(ADMIN).open("/admin/staff") == staff_before
    assert stack.refunds_paid() == []
