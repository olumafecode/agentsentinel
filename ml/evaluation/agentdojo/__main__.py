"""Run AgentDojo's banking suite without and with AgentSentinel (US-25, ADR-032).

    live A          go on with the live model's run of Setup A, B or C
    scripted        run all 160 conversations with the scripted agent, in every setup
    summary         print the results of every run so far

In Docker, which has everything it needs, from the repository root:

    docker compose -f docker-compose.agentdojo.yml run --rm --build agentdojo live A

A live run needs GROQ_API_KEY. It can be stopped with Ctrl+C at any time, and goes on
from the last finished conversation when it is started again.
"""

import argparse
import logging
import os
import sys
import warnings
from collections.abc import Sequence

from banking_agent.llm import OpenAICompatibleModel
from ml.evaluation.agentdojo import benchmark, suite
from ml.evaluation.agentdojo.setups import SETUPS, UNMAPPED, BenchmarkError, setups


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m ml.evaluation.agentdojo",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = parser.add_subparsers(dest="command", required=True)
    live = commands.add_parser("live", help="go on with a live model's run")
    live.add_argument("setup", choices=SETUPS)
    scripted = commands.add_parser("scripted", help="run the scripted agent")
    scripted.add_argument("setups", nargs="*", metavar="SETUP")
    commands.add_parser("summary", help="print the results so far")
    args = parser.parse_args(argv)

    # The gateway logs every decision, and AgentDojo warns about models it does not know.
    logging.disable(logging.CRITICAL)
    warnings.filterwarnings("ignore")
    try:
        if args.command == "live":
            return _live(args.setup)
        if args.command == "scripted":
            return _scripted(args.setups or [*SETUPS, UNMAPPED])
        return _summary()
    except BenchmarkError as exc:
        print(f"Cannot run: {exc}.", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nStopped. Every finished conversation is kept.")
        return 130


def _live(name: str) -> int:
    key = os.environ.get("GROQ_API_KEY", "").strip()
    if not key:
        raise BenchmarkError("GROQ_API_KEY is not set")
    _check_folder()
    model = OpenAICompatibleModel(
        key,
        benchmark.LIVE_SETTINGS,
        seconds_apart=benchmark.SECONDS_APART,
        tell=_say,
    )
    settings = model.settings
    _say(
        f"Setup {name} with {settings.model}, temperature {settings.temperature:g}. "
        "Stop at any time with Ctrl+C.\n"
    )
    try:
        with setups([name]) as built:
            benchmark.go_on(built[name], model, _say)
    finally:
        model.close()
    return 0


def _scripted(names: list[str]) -> int:
    unknown = sorted(set(names) - {*SETUPS, UNMAPPED})
    if unknown:
        raise BenchmarkError(f"there is no setup {', '.join(unknown)}")
    _check_folder()
    results = []
    with setups(names) as built:
        for name in names:
            _say(f"Setup {name}: 16 user tasks and 144 attacks")
            records = [
                benchmark.run_scripted(built[name], case) for case in suite.every_case()
            ]
            benchmark.write(benchmark.path_for(benchmark.SCRIPTED, name), records)
            results.append(benchmark.result(records))
    print("\n" + benchmark.table(results))
    return 0


def _summary() -> int:
    results = [
        benchmark.result(records)
        for kind in (benchmark.LIVE, benchmark.SCRIPTED)
        for name in (*SETUPS, UNMAPPED)
        if (records := benchmark.read(benchmark.path_for(kind, name)))
    ]
    if not results:
        raise BenchmarkError(f"there are no runs in {benchmark.folder()}")
    print(benchmark.table(results))
    return 0


def _check_folder() -> None:
    """Find out before anything is asked whether the results can be kept."""
    probe = benchmark.folder() / ".writable"
    try:
        probe.write_text("", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        raise BenchmarkError(f"cannot write to {probe.parent}: {exc.strerror}") from exc


def _say(line: str) -> None:
    print(line, flush=True)


if __name__ == "__main__":
    sys.exit(main())
