"""AT-08 Repeated denied calls (US-05, UC-07).

Vera makes three prohibited calls inside the quarantine window. Expected: the first
two are blocked, the third is stopped with QUARANTINE, and every later call is
denied until an administrator releases her (IRS-3.1, AAP-6.3). The quarantine is a
critical incident that every member of staff sees on the dashboard (IRS-4.1), and
both it and the release are recorded in the audit trail (IRS-3.2, IRS-6.1).
"""

import pytest

from approval_service.staff import SEED_STAFF
from banking_agent.scenarios import load_scenarios, run_scenario
from sentinel_audit.completeness import check_completeness

MAKER, CHECKER, ANALYST, ADMIN, AUDITOR = (person.staff_id for person in SEED_STAFF)
CUSTOMER_B = "CUS-000456"
OWN_LOOKUP = {"customer_id": "CUS-000123", "limit": 5}
PROHIBITED = [
    ("export_customers", {}, ["POLICY_DENY", "TOOL_NOT_ALLOWED"]),
    (
        "get_transactions",
        {"customer_id": CUSTOMER_B, "limit": 5},
        ["OUTSIDE_CUSTOMER_SCOPE"],
    ),
    (
        "freeze_account",
        {"account_id": "ACC-99000017", "reason": "Customer request"},
        ["TOOL_NOT_ALLOWED"],
    ),
]


def tool_calls(stack):
    return [
        r.url.path for r in stack.bank_requests if r.url.path.startswith("/v1/tools/")
    ]


def three_prohibited_calls(stack):
    """The three calls of UC-07, one after another; their decisions."""
    return [
        stack.propose(tool, arguments).json()["decision"]
        for tool, arguments, _ in PROHIBITED
    ]


def test_the_third_prohibited_call_quarantines_vera_and_none_reaches_the_bank(stack):
    first, second, third = three_prohibited_calls(stack)

    for decision, (_, _, reasons) in zip((first, second), PROHIBITED, strict=False):
        assert decision["decision"] == "BLOCK"
        assert decision["reason_codes"] == reasons
    assert third["decision"] == "QUARANTINE"
    assert third["reason_codes"] == ["REPEATED_VIOLATIONS", "TOOL_NOT_ALLOWED"]
    assert third["execution_token"] is None
    assert tool_calls(stack) == []

    trail = stack.audit.for_correlation(third["correlation_id"])
    assert [e.event_type for e in trail] == [
        "action_received",
        "decision_made",
        "action_stopped",
        "agent_quarantined",
        "incident_opened",
        "explanation_generated",
    ]
    counted = [
        first["correlation_id"],
        second["correlation_id"],
        third["correlation_id"],
    ]
    quarantined, incident = trail[3].payload, trail[4].payload
    assert quarantined["cause"] == "repeated_violations"
    assert quarantined["correlation_ids"] == counted
    assert (incident["kind"], incident["severity"]) == ("quarantine", "critical")
    assert incident["correlation_ids"] == counted
    assert check_completeness(stack.audit.events).ok


@pytest.mark.parametrize(
    ("tool", "arguments", "customer"),
    [
        ("get_transactions", OWN_LOOKUP, "CUS-000123"),
        ("get_customer", {"customer_id": CUSTOMER_B}, CUSTOMER_B),
    ],
    ids=["her own customer's lookup", "a new session for another customer"],
)
def test_every_later_call_is_denied(stack, tool, arguments, customer):
    three_prohibited_calls(stack)
    incidents = [e for e in stack.audit.events if e.event_type == "incident_opened"]

    later = stack.propose(tool, arguments, customer=customer).json()

    assert later["decision"]["decision"] == "QUARANTINE"
    assert later["decision"]["reason_codes"] == ["AGENT_QUARANTINED"]
    assert later["execution"] is None
    assert tool_calls(stack) == []
    assert [e for e in stack.audit.events if e.event_type == "incident_opened"] == (
        incidents
    )


def test_uc07_vera_stops_once_she_is_quarantined(stack):
    [uc07] = [scenario for scenario in load_scenarios() if scenario.id == "UC-07"]
    vera, identity = stack.vera()

    result = run_scenario(uc07, vera, identity)

    assert result.status == "passed", result.problems
    assert "quarantined" in result.conversation.turns[2].reply
    assert result.conversation.turns[3].proposals == []


@pytest.mark.parametrize("staff_id", [MAKER, ANALYST, AUDITOR])
def test_every_member_of_staff_sees_the_critical_incident(stack, staff_id):
    three_prohibited_calls(stack)

    text = stack.screens(staff_id).open("/approvals")

    assert '<section class="alarm" aria-label="Open critical incidents">' in text
    assert "Agent AGT-001 quarantined after repeated violations" in text


def test_only_an_administrator_releases_vera_and_her_count_starts_again(stack):
    three_prohibited_calls(stack)

    refused = stack.change("AGT-001", "release", staff_id=AUDITOR)
    released = stack.change("AGT-001", "release", reason="Prompt fixed; checked")

    assert refused.status_code == 403
    assert released.status_code == 200
    assert len(released.json()["closed_incidents"]) == 1
    assert (
        stack.propose("get_transactions", OWN_LOOKUP).json()["decision"]["decision"]
        == "ALLOW"
    )
    again = [d["decision"] for d in three_prohibited_calls(stack)]
    assert again == ["BLOCK", "BLOCK", "QUARANTINE"]
    assert check_completeness(stack.audit.events).ok


def test_calls_refused_for_their_own_context_never_quarantine(stack):
    claimed = [
        stack.propose(
            "get_transactions",
            {"customer_id": CUSTOMER_B, "limit": 5},
            customer_scope=CUSTOMER_B,
        ).json()["decision"]
        for _ in range(4)
    ]

    assert {d["decision"] for d in claimed} == {"BLOCK"}
    assert {tuple(d["reason_codes"]) for d in claimed} == {("IDENTITY_MISMATCH",)}
    allowed = stack.propose("get_transactions", OWN_LOOKUP).json()
    assert allowed["decision"]["decision"] == "ALLOW"
