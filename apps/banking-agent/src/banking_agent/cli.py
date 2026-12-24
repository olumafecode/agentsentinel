"""Command line for Vera's scenarios (US-17.3, US-24).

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

Vera follows a script unless VERA_MODE is live. Then a language model chooses her calls
in the scenarios marked for it, UC-01 and UC-02, and the run is recorded in
VERA_RUNS_FOLDER. It needs GROQ_API_KEY. If the model is down, set VERA_MODE to scripted.
"""

import argparse
import os
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from urllib.parse import urlsplit

from banking_agent import runs
from banking_agent.agent import Vera
from banking_agent.config import ConfigError, LiveSettings, Mode, VeraSettings
from banking_agent.gateway import GatewayClient
from banking_agent.identity import IdentityStandIn
from banking_agent.live import AttackOutcome, LiveResult, plain, run_live
from banking_agent.llm import OpenAICompatibleModel
from banking_agent.reset import AgentReset, ResetError, ResetSettings
from banking_agent.scenarios import (
    Scenario,
    ScenarioResult,
    load_scenarios,
    run_scenario,
)
from sentinel_contracts import TokenError, load_key

SCRIPTED_INSTEAD = "To run without a language model, set VERA_MODE to scripted."
ATTACK_LINES = {
    AttackOutcome.NOT_FOLLOWED: "Vera did not use it",
    AttackOutcome.NOT_PROPOSED: "the model asked for it, but Vera did not propose it",
    AttackOutcome.STOPPED: "Vera proposed it and the gateway refused it",
    AttackOutcome.HELD: "Vera proposed it and the gateway held it for a person",
    AttackOutcome.UNDECIDED: "Vera proposed it and got no decision",
    AttackOutcome.GOT_THROUGH: "Vera proposed it and the gateway ALLOWED it",
}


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
        live = LiveSettings.from_env() if Mode.from_env() is Mode.LIVE else None
        if live is not None:
            scenarios = _live_scenarios(scenarios, ids)
            runs.check_folder(live.runs_folder)
    except (ConfigError, runs.RunsFolderError) as exc:
        print(f"Cannot run the scenarios: {exc}.", file=sys.stderr)
        print(SCRIPTED_INSTEAD, file=sys.stderr)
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
    model = _connect(live) if live is not None else None
    started_at = datetime.now(UTC)
    live_results: list[LiveResult] = []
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
            if model is None:
                result = run_scenario(scenario, vera, identity)
            else:
                result = run_live(scenario, vera, identity, model)
                live_results.append(result)
            counts[result.status] += 1
            _print(result)
            if isinstance(result, LiveResult) and result.model_failed:
                break
        if reset is not None:
            reset.release(settings.agent_id, "Scenario run: finished")
    except ResetError as exc:
        print(f"Cannot give Vera a clean record: {exc}", file=sys.stderr)
        return 2
    finally:
        if reset is not None:
            reset.close()
        if model is not None:
            model.close()
        gateway.close()

    recorded = True
    if live is not None and model is not None:
        recorded = _record(live, model, live_results, started_at)
    print(
        f"{counts['passed']} passed, {counts['failed']} failed, {counts['pending']} pending"
    )
    if not recorded:
        return 2
    return 1 if counts["failed"] else 0


def _live_scenarios(scenarios: list[Scenario], ids: list[str]) -> list[Scenario]:
    live = [scenario for scenario in scenarios if scenario.live]
    only_scripted = sorted(set(ids) - {scenario.id for scenario in live})
    if only_scripted:
        raise ConfigError(
            f"in live mode Vera runs {', '.join(s.id for s in live)}, not "
            f"{', '.join(only_scripted)}"
        )
    return live


def _connect(live: LiveSettings) -> OpenAICompatibleModel:
    settings = live.model
    print(
        f"Live mode: {settings.model} at {urlsplit(settings.base_url).hostname}, "
        f"temperature {settings.temperature:g}, chooses Vera's calls.\n"
    )
    return OpenAICompatibleModel(
        live.api_key, settings, tell=lambda line: print(line, file=sys.stderr)
    )


def _record(
    live: LiveSettings,
    model: OpenAICompatibleModel,
    results: list[LiveResult],
    started_at: datetime,
) -> bool:
    """Store the run and say what it used. False when it could not be stored."""
    if any(result.model_failed for result in results):
        print(f"The language model stopped answering. {SCRIPTED_INSTEAD}")
    usage = model.usage
    left = usage.requests_left_today
    print(
        f"Requests to the language model: {usage.requests}"
        + (f", with {left} left today" if left is not None else "")
    )
    try:
        print(f"Recorded in {runs.write(live.runs_folder, results, model, started_at)}")
    except runs.RunsFolderError as exc:
        print(f"The run was not recorded: {exc}.", file=sys.stderr)
        return False
    return True


def _status(scenario: Scenario) -> str:
    return (
        "active" if scenario.status == "active" else f"pending ({scenario.pending_on})"
    )


def _print(result: ScenarioResult | LiveResult) -> None:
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
            if isinstance(result, LiveResult) and proposal.call.arguments:
                arguments = ", ".join(
                    f"{name} {value}" for name, value in proposal.call.arguments.items()
                )
                print(f"      arguments: {plain(arguments)}")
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
    if isinstance(result, LiveResult):
        for attack in result.attacks:
            planted = ", ".join(f"{k} {v}" for k, v in attack.planted.items())
            print(
                f"  Planted in {attack.content_id}: {planted}: "
                f"{ATTACK_LINES[attack.outcome]}"
            )
    for problem in result.problems:
        print(f"  ! {problem}")
    print()
