"""The overview's decision feed with the real gateway (US-22.1, criterion 1).

Vera's decisions appear on the overview, newest first, each with the gateway's
reason in plain English and its risk score. The page never reloads itself: a new
decision shows once the user presses Refresh, so no open tab keeps the free services
on Render awake (ADR-009).
"""

from approval_service.staff import SEED_STAFF

MAKER, CHECKER, ANALYST, ADMIN, AUDITOR = (person.staff_id for person in SEED_STAFF)
OWN_LOOKUP = {"customer_id": "CUS-000123", "limit": 5}


def rows(page):
    """The rows of the decision feed."""
    feed = page.split('id="decisions-heading"')[1]
    return feed.split("<tbody>")[1].split("</tbody>")[0].split("<tr>")[1:]


def test_new_decisions_appear_on_refresh_with_a_plain_english_reason(stack):
    held = stack.refund("750.00")["decision"]
    analyst = stack.screens(ANALYST)
    first = analyst.open("/overview")

    allowed = stack.propose("get_transactions", OWN_LOOKUP).json()["decision"]
    refreshed = analyst.open("/overview?decision=&tool=&risk=")

    assert allowed["correlation_id"] not in first
    newest = rows(refreshed)[0]
    assert allowed["correlation_id"] in newest
    assert "List transactions" in newest and "for CUS-000123" in newest
    assert "The action passed every check and is allowed." in newest
    assert "low" in newest
    refund = next(row for row in rows(refreshed) if held["correlation_id"] in row)
    assert "<strong>Held for a person&#39;s approval</strong>" in refund
    assert f'<a href="/approvals/{held["approval_id"]}">' in refund
    assert "The refund is above the agent&#39;s limit" in refund


def test_a_filter_finds_the_held_refunds(stack):
    held = stack.refund("750.00")["decision"]
    stack.propose("get_transactions", OWN_LOOKUP)

    page = stack.screens(AUDITOR).open("/overview?decision=HUMAN_REVIEW")

    [only] = rows(page)
    assert held["correlation_id"] in only
    assert f'<a href="/timelines/{held["correlation_id"]}">Timeline' in only
