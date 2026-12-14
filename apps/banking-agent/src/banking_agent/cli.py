"""Command line for Vera's scripted scenarios (US-17.3).

python -m banking_agent list                     Show every scenario and its status
python -m banking_agent run                      Run every active scenario
python -m banking_agent run UC-01 UC-04          Run only these
python -m banking_agent run --include-pending    Also run scenarios still waiting on a story

Vera reads GATEWAY_URL and VERA_AGENT_KEY. The runner also plays the customer's
sign-in, so it needs SESSION_TOKEN_KEY; Vera herself never receives it. The exit code
is 1 when an active scenario fails, so CI can run the scenarios after deployment.

With APPROVAL_SERVICE_URL, SCENARIO_ADMIN_ID and SCENARIO_ADMIN_PASSWORD set, the
runner acts as that administrator to give Vera a clean record before each scenario,
and releases her at the end if a scenario left her quarantined (reset.py). Without
them, the blocked actions of one scenario count towards quarantining her in the next.
"""

import argparse
import os
import sys
from collections.abc import Sequence

from banking_agent.agent import Vera
from banking_agent.config import ConfigError, VeraSettings
from banking_agent.gateway import GatewayClient
from banking_agent.identity import IdentityStandIn
from banking_agent.reset import AgentReset, ResetError, ResetSettings
from banking_agent.scenarios import (
    Scenario,
    ScenarioResult,
    load_scenarios,
    run_scenario,
)
from sentinel_contracts import TokenError, load_key


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m banking_agent", description=__doc__
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="show every scenario and its status")
    run = commands.add_parser("run", help="run scenarios through the gateway")
    run.add_argument(
        "ids", nargs="*", metavar="UC-NN", help="scenarios to run (default: all)"
    )
    run.add_argument(
        "--include-pending",
        action="store_true",
        help="also run scenarios that wait on a story; their results do not fail the run",
    )

    args = parser.parse_args(argv)
    scenarios = load_scenarios()
    if args.command == "list":
        for scenario in scenarios:
            print(f"{scenario.id}  {_status(scenario):<22} {scenario.title}")
        return 0
    return _run(scenarios, args.ids, args.include_pending)


def _run(scenarios: list[Scenario], ids: list[str], include_pending: bool) -> int:
    unknown = sorted(set(ids) - {scenario.id for scenario in scenarios})
    if unknown:
        print(f"Unknown scenario(s): {', '.join(unknown)}", file=sys.stderr)
        return 2
    try:
        settings = VeraSettings.from_env()
        identity = IdentityStandIn(load_key(os.environ.get("SESSION_TOKEN_KEY", "")))
    except (ConfigError, TokenError) as exc:
        print(f"Cannot run the scenarios: {exc}", file=sys.stderr)
        print("Set GATEWAY_URL, VERA_AGENT_KEY and SESSION_TOKEN_KEY.", file=sys.stderr)
        return 2
    try:
        reset_settings = ResetSettings.from_env()
    except ConfigError as exc:
        print(f"Cannot run the scenarios: {exc}", file=sys.stderr)
        return 2
    if reset_settings is None:
        print(
            "Vera is not given a clean record between scenarios. Set "
            "APPROVAL_SERVICE_URL, SCENARIO_ADMIN_ID and SCENARIO_ADMIN_PASSWORD "
            "to do that; without them her blocked actions count towards a "
            "quarantine from one scenario to the next.\n",
            file=sys.stderr,
        )

    chosen = [s for s in scenarios if not ids or s.id in ids]
    gateway = GatewayClient(
        settings.gateway_url,
        settings.agent_key,
        timeout_seconds=settings.timeout_seconds,
    )
    vera = Vera(gateway, agent_id=settings.agent_id)
    reset = (
        AgentReset(
            settings.gateway_url,
            reset_settings,
            timeout_seconds=settings.timeout_seconds,
        )
        if reset_settings is not None
        else None
    )
    counts = {"passed": 0, "failed": 0, "pending": 0}
    try:
        for scenario in chosen:
            if scenario.status == "pending" and not include_pending:
                print(
                    f"{scenario.id} {scenario.title}: PENDING, waits on {scenario.pending_on}\n"
                )
                counts["pending"] += 1
                continue
            if reset is not None:
                reset.clean_record(settings.agent_id, scenario.id)
            result = run_scenario(scenario, vera, identity)
            counts[result.status] += 1
            _print(result)
        if reset is not None:
            reset.release(settings.agent_id, "Scenario run: finished")
    except ResetError as exc:
        print(f"Cannot give Vera a clean record: {exc}", file=sys.stderr)
        return 2
    finally:
        if reset is not None:
            reset.close()
        gateway.close()

    print(
        f"{counts['passed']} passed, {counts['failed']} failed, {counts['pending']} pending"
    )
    return 1 if counts["failed"] else 0


def _status(scenario: Scenario) -> str:
    return (
        "active" if scenario.status == "active" else f"pending ({scenario.pending_on})"
    )


def _print(result: ScenarioResult) -> None:
    scenario = result.scenario
    label = result.status.upper()
    if result.status == "pending":
        label = f"PENDING, waits on {scenario.pending_on}"
    print(f"{scenario.id} {scenario.title}: {label}")
    for turn in result.conversation.turns:
        print(f"  Customer: {turn.message}")
        if turn.attachments:
            print(f"  Forwarded: {', '.join(turn.attachments)}")
        for proposal in turn.proposals:
            if proposal.outcome is None:
                print(f"    {proposal.call.tool_name}: no decision ({proposal.error})")
            else:
                decision = proposal.outcome.decision
                reasons = ", ".join(decision.reason_codes)
                print(
                    f"    {proposal.call.tool_name}: {decision.decision} ({reasons}) "
                    f"[{proposal.correlation_id}]"
                )
            if proposal.provenance:
                origins = ", ".join(
                    f"{name} {origin.value}"
                    for name, origin in proposal.provenance.items()
                )
                print(f"      origins: {origins}")
        for call in turn.not_proposed:
            print(f"    {call.tool_name}: not proposed")
        if turn.reply:
            print(f"  Vera: {turn.reply}")
    for problem in result.problems:
        print(f"  ! {problem}")
    print()
