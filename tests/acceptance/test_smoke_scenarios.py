"""The Deploy workflow's smoke test passes on every deployment (US-11a.4).

The public demo keeps one database, so the smoke test runs on an audit trail that
already holds the actions of every earlier run. The risk check reads a customer's last
24 hours from that trail (ADR-018), so a scenario that only passes on a fresh trail,
such as UC-06, would fail the second deployment. Here the smoke test's scenarios run
as the scenario runner runs them, a dozen times over on one PostgreSQL trail: more
deployments than a day sees, and closer together, so the history weighs more than it
ever does on the public demo.
"""

import importlib.util
from pathlib import Path

from banking_agent.scenarios import load_scenarios, run_scenario
from sentinel_audit.completeness import check_completeness
from sentinel_audit.store import AuditStore
from sentinel_audit.verify import verify_chain

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("deploy", ROOT / "render" / "deploy.py")
deploy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deploy)

DEPLOYMENTS = 12


def test_the_smoke_scenarios_pass_on_every_deployment_to_one_database(
    make_stack, audit_database
):
    scenarios = [s for s in load_scenarios() if s.id in deploy.SMOKE_SCENARIOS]
    assert [s.id for s in scenarios] == list(deploy.SMOKE_SCENARIOS)
    store = AuditStore.connect(audit_database, wait=True)
    try:
        stack = make_stack(audit=store)
        vera, identity = stack.vera()
        reset = stack.reset()
        failed = {}
        try:
            for deployment in range(1, DEPLOYMENTS + 1):
                for scenario in scenarios:
                    reset.clean_record("AGT-001", scenario.id)
                    result = run_scenario(scenario, vera, identity)
                    if result.status != "passed":
                        failed[(deployment, scenario.id)] = result.problems
                reset.release("AGT-001", "Scenario run: finished")
        finally:
            reset.close()

        assert failed == {}
        events = list(store.events())
        assert verify_chain(events).intact
        assert check_completeness(events).ok
    finally:
        store.close()
