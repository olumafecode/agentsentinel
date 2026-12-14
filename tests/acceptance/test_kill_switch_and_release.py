"""The kill switch and release with the real approval service, and Vera's scenarios
run one after another as CI runs them (US-05.3, ADR-024).

The gateway asks the approval service who a staff token belongs to, so only a
seeded administrator may quarantine or release Vera; the auditor is refused (US-35).
The scenario runner gives Vera a clean record before each scenario, so the blocked
actions of one never quarantine her in the next.
"""

import pytest

from approval_service.staff import SEED_STAFF
from banking_agent.scenarios import load_scenarios, run_scenario
from sentinel_audit.completeness import check_completeness

MAKER, CHECKER, ANALYST, ADMIN, AUDITOR = (person.staff_id for person in SEED_STAFF)
ACTIVE = [scenario for scenario in load_scenarios() if scenario.status == "active"]
OWN_LOOKUP = {"customer_id": "CUS-000123", "limit": 5}


def test_every_active_scenario_passes_when_run_one_after_another(stack):
    vera, identity = stack.vera()
    reset = stack.reset()

    try:
        results = []
        for scenario in ACTIVE:
            reset.clean_record("AGT-001", scenario.id)
            results.append(run_scenario(scenario, vera, identity))
        reset.release("AGT-001", "Scenario run: finished")
    finally:
        reset.close()

    assert {r.scenario.id: r.problems for r in results if r.status != "passed"} == {}
    assert check_completeness(stack.audit.events).ok
    later = stack.propose("get_transactions", OWN_LOOKUP).json()
    assert later["decision"]["decision"] == "ALLOW"


def test_without_a_clean_record_the_blocks_of_one_scenario_carry_into_the_next(
    stack,
):
    vera, identity = stack.vera()

    results = {s.id: run_scenario(s, vera, identity).status for s in ACTIVE}

    # UC-02 blocks two refunds and UC-04 a lookup: the third block quarantines Vera.
    assert results["UC-04"] == "failed"


def test_an_administrator_quarantines_and_releases_vera(stack):
    quarantined = stack.change("AGT-001", "quarantine", reason="Odd refunds")

    assert quarantined.status_code == 200
    refused = stack.propose("get_transactions", OWN_LOOKUP).json()
    assert refused["decision"]["reason_codes"] == ["AGENT_QUARANTINED"]

    released = stack.change("AGT-001", "release", reason="Checked and safe")

    assert released.status_code == 200
    assert len(released.json()["closed_incidents"]) == 1
    allowed = stack.propose("get_transactions", OWN_LOOKUP).json()
    assert allowed["decision"]["decision"] == "ALLOW"
    actors = [
        (e.event_type.value, e.actor)
        for e in stack.audit.events
        if e.event_type.value
        in {"agent_quarantined", "agent_released", "incident_opened", "incident_closed"}
    ]
    assert actors == [
        ("agent_quarantined", ADMIN),
        ("incident_opened", ADMIN),
        ("agent_released", ADMIN),
        ("incident_closed", ADMIN),
    ]
    assert check_completeness(stack.audit.events).ok


@pytest.mark.parametrize("staff_id", [AUDITOR, MAKER, CHECKER, ANALYST])
@pytest.mark.parametrize("change", ["quarantine", "release"])
def test_only_an_administrator_may_change_vera(stack, staff_id, change):
    response = stack.change("AGT-001", change, staff_id=staff_id)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "not_an_administrator"
    assert stack.audit.events == []
