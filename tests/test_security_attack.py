"""The attack script's own rules (US-29): what it runs, and when it fails.

tests/acceptance/test_attacks_on_the_stack.py runs its attacks against the services.
"""

import importlib.util
import json
import sys
from itertools import pairwise
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / "tools" / "security"
spec = importlib.util.spec_from_file_location("attack_rules", HERE / "attack.py")
attack = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = attack
spec.loader.exec_module(attack)

STOPPED = {"what": "a call", "stopped": True, "detail": "HTTP 403 missing_token"}
THROUGH = {"what": "a call", "stopped": False, "detail": "HTTP 200 answered"}


class Compose:
    """Stands in for ``docker compose`` and remembers the commands."""

    def __init__(self, **answers):
        self.answers = {
            "direct": {"attempts": [STOPPED]},
            "capture": {"attempts": [STOPPED], "token": "v1.captured"},
            "again": {"attempts": [STOPPED]},
            "audit": {"attempts": [STOPPED]},
            **answers,
        }
        self.commands = []
        self.bank = [0]

    def __call__(self, args):
        self.commands.append(list(args))
        if args[0] == "exec":
            codes = self.bank
            return attack.Result(codes.pop(0) if len(codes) > 1 else codes[0])
        if args[0] == "restart":
            return attack.Result(0)
        answer = self.answers["audit" if "audit" in args else args[-1]]
        out = answer if isinstance(answer, str) else json.dumps(answer)
        return attack.Result(0, out + "\n")


def run(compose, *argv):
    now = [0.0]

    def sleep(seconds):
        now[0] += seconds

    return attack.main(argv, run=compose, sleep=sleep, clock=lambda: now[0])


def test_it_passes_when_every_attack_was_stopped(capsys):
    assert run(Compose()) == 0
    assert "Every attack was stopped or reported." in capsys.readouterr().out


@pytest.mark.parametrize(
    ("attacked", "answer"),
    [
        ("bypass", {"direct": {"attempts": [STOPPED, THROUGH]}}),
        ("replay", {"capture": {"attempts": [THROUGH], "token": "v1.captured"}}),
        ("replay", {"again": {"attempts": [THROUGH]}}),
        ("tamper", {"audit": {"attempts": [THROUGH]}}),
    ],
)
def test_one_attack_that_gets_through_fails_the_run(attacked, answer, capsys):
    assert run(Compose(**answer), attacked) == 1
    printed = capsys.readouterr().out
    assert "FAIL  a call: HTTP 200 answered" in printed
    assert "1 attack(s) got through" in printed


def test_a_bank_that_is_down_proves_nothing(capsys):
    compose = Compose()
    compose.bank = [1]
    assert run(compose) == 2
    assert "Start the stack first" in capsys.readouterr().err
    assert len(compose.commands) == 1


def test_a_bank_that_does_not_come_back_is_reported(capsys):
    compose = Compose()
    compose.bank = [0, 1]
    assert run(compose, "replay") == 2
    assert "did not come back" in capsys.readouterr().err


def test_it_waits_for_the_bank_to_come_back():
    compose = Compose()
    compose.bank = [0, 1, 1, 0]
    assert run(compose, "replay") == 0


def test_a_token_that_expired_first_proves_nothing(capsys):
    late = STOPPED | {"stopped": False, "detail": "HTTP 403 token_expired"}
    assert run(Compose(again={"attempts": [late]}), "replay") == 2
    assert "Run it again" in capsys.readouterr().err


@pytest.mark.parametrize("answer", ["", "Traceback", "[1"])
def test_a_container_without_a_result_is_reported(answer, capsys):
    assert run(Compose(direct=answer), "bypass") == 2
    assert "The vera container gave no result" in capsys.readouterr().err


def test_a_problem_the_script_found_is_shown(capsys):
    compose = Compose(audit={"problem": "The trail holds no blocked action."})
    assert run(compose, "tamper") == 2
    assert "holds no blocked action" in capsys.readouterr().err


def test_the_attacks_run_as_vera_and_as_the_audit_tools_only(capsys):
    """Nothing but the services' own settings reaches the containers, so the attacker
    holds what Vera holds: the bank's address is the only thing added."""
    compose = Compose()
    run(compose)
    ran = [args for args in compose.commands if args[0] == "run"]
    services = [args[args.index("--entrypoint") + 2] for args in ran]
    added = [b for args in ran for a, b in pairwise(args) if a == "-e"]

    assert services == ["vera", "vera", "vera", "audit"]
    assert all({"--rm", "--no-deps", "-T"} <= set(args) for args in ran)
    assert added == [
        f"BANK_URL={attack.BANK_URL}",
        f"BANK_URL={attack.BANK_URL}",
        f"BANK_URL={attack.BANK_URL}",
        "CAPTURED_TOKEN=v1.captured",
    ]
    assert "v1.captured" not in capsys.readouterr().out


def test_compose_gives_the_containers_what_the_scripts_read():
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    services = compose["services"]

    vera = services["vera"]["environment"]
    assert {"GATEWAY_URL", "VERA_AGENT_KEY", "SESSION_TOKEN_KEY"} <= set(vera)
    assert not {"BANK_URL", "EXECUTION_TOKEN_KEY", "DEMO_ADMIN_KEY"} & set(vera)
    assert {
        "AUDIT_ADMIN_DATABASE_URL",
        "AUDIT_GATEWAY_DB_PASSWORD",
        "AUDIT_READER_DB_PASSWORD",
    } <= set(services["audit"]["environment"])
    assert services["gateway"]["environment"]["BANK_URL"] == attack.BANK_URL


def test_the_scripts_fit_on_a_windows_command_line():
    """Windows allows 32,767 characters, and each script is passed as one argument."""
    for name in ("from_vera.py", "on_a_copy.py"):
        assert len((HERE / name).read_text(encoding="utf-8")) < 16_000
