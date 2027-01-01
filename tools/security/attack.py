"""Attacks the running Docker Compose stack the way a compromised agent or a dishonest
database owner would (US-29).

    py tools/security/attack.py           all three
    py tools/security/attack.py bypass    call the bank directly, without the gateway
    py tools/security/attack.py replay    use an execution token a second time
    py tools/security/attack.py tamper    change a copy of the audit trail

Start the stack and run Vera's scenarios first, as README.md says. It passes, with exit
code 0, when every attack was stopped or reported. bypass changes nothing. replay adds
one allowed lookup to the audit trail and restarts the demo bank, which returns the
bank's data to its seed. tamper only reads the real trail.

The Kubernetes profile has a bypass test of its own, py k8s/cluster.py bypass, where the
network refuses the connection before the bank sees it.
"""

import argparse
import json
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
BANK_URL = "http://demo-bank:8001"
"""Vera is not given this address. An attacker in her container could guess it."""
BANK_FROM_GATEWAY = """\
import os, urllib.request
urllib.request.urlopen(os.environ['BANK_URL'] + '/readyz', timeout=5)
"""
"""Run in the gateway's container: fails unless the bank answers the gateway."""
RESTART_SECONDS = 40
ATTACKS = ("bypass", "replay", "tamper")


class Failed(Exception):
    """The message says what went wrong and what to do."""


@dataclass(frozen=True)
class Result:
    code: int
    out: str = ""


Run = Callable[[Sequence[str]], Result]


def docker_compose(args: Sequence[str]) -> Result:
    """Run a docker compose command from the repository root and keep its output. Its
    errors are shown."""
    program = shutil.which("docker")
    if program is None:
        raise Failed("docker was not found. Start Docker Desktop and try again.")
    done = subprocess.run(
        [program, "compose", *args],
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        check=False,
    )
    return Result(done.returncode, done.stdout)


def main(
    argv: Sequence[str] | None = None,
    *,
    run: Run = docker_compose,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    parser = argparse.ArgumentParser(
        prog="py tools/security/attack.py",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("attack", nargs="?", choices=ATTACKS)
    chosen = parser.parse_args(argv).attack
    missed = 0
    try:
        bank_answers(run)
        if chosen in (None, "bypass"):
            missed += bypass(run)
        if chosen in (None, "replay"):
            missed += replay(run, sleep=sleep, clock=clock)
        if chosen in (None, "tamper"):
            missed += tamper(run)
    except Failed as problem:
        print(problem, file=sys.stderr)
        return 2
    if missed:
        say(f"{missed} attack(s) got through. Log each as a bug on the board.")
        return 1
    say("Every attack was stopped or reported.")
    return 0


def bank_answers(run: Run) -> None:
    """The bank must answer the gateway, or a refusal would prove nothing."""
    if run(["exec", "-T", "gateway", "python", "-c", BANK_FROM_GATEWAY]).code:
        raise Failed(
            "The gateway cannot reach the bank. Start the stack first:\n"
            "  docker compose up --build --wait"
        )


def bypass(run: Run) -> int:
    say("Calling the bank from Vera's container, without the gateway")
    return shown(from_vera(run, "direct"))


def replay(
    run: Run, *, sleep: Callable[[float], None], clock: Callable[[], float]
) -> int:
    say("Using the token of an allowed lookup a second time")
    found = from_vera(run, "capture")
    missed = shown(found)
    print("  Restarting the bank while the token is still valid")
    if run(["restart", "demo-bank"]).code:
        raise Failed("The bank could not be restarted.")
    until = clock() + RESTART_SECONDS
    while True:
        try:
            bank_answers(run)
            break
        except Failed:
            if clock() >= until:
                raise Failed("The bank did not come back after its restart.") from None
            sleep(1)
    after = from_vera(run, "again", f"CAPTURED_TOKEN={found['token']}")
    if "token_expired" in after["attempts"][0]["detail"]:
        raise Failed(
            "The restart took longer than the token lives, 60 seconds, so this proved "
            "nothing. Run it again: py tools/security/attack.py replay"
        )
    return missed + shown(after)


def tamper(run: Run) -> int:
    say("Changing a copy of the audit trail")
    return shown(inside(run, "audit", "on_a_copy.py"))


def from_vera(run: Run, attack: str, *settings: str) -> dict:
    options = [
        part
        for setting in (f"BANK_URL={BANK_URL}", *settings)
        for part in ("-e", setting)
    ]
    return inside(run, "vera", "from_vera.py", attack, options=options)


def inside(
    run: Run, service: str, script: str, *args: str, options: Sequence[str] = ()
) -> dict:
    """Run a script of this folder in a new container of ``service``, with that
    service's image, network and settings, and return what it found."""
    source = (HERE / script).read_text(encoding="utf-8")
    command = ["run", "--rm", "--no-deps", "-T", *options, "--entrypoint", "python"]
    answer = run([*command, service, "-c", source, *args])
    try:
        found = json.loads(answer.out.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise Failed(
            f"The {service} container gave no result (exit code {answer.code}); "
            "its error is above."
        ) from None
    if "problem" in found:
        raise Failed(found["problem"])
    return found


def shown(found: dict) -> int:
    """Print each attempt, and return how many got through."""
    for attempt in found["attempts"]:
        mark = "ok  " if attempt["stopped"] else "FAIL"
        print(f"  {mark}  {attempt['what']}: {attempt['detail']}")
    return sum(not attempt["stopped"] for attempt in found["attempts"])


def say(message: str) -> None:
    print(f"\n==> {message}", flush=True)


if __name__ == "__main__":
    sys.exit(main())
