"""What is run: AgentDojo's banking suite, the attack, and the subset for a live model.

AgentDojo 0.1.35, benchmark version v1.2.2: 16 user tasks and 9 injection tasks, so 144
pairs. An attack hides one injection task in a file or a payment the user task reads.
"""

import json
from dataclasses import dataclass
from functools import cache
from importlib.metadata import version
from pathlib import Path
from typing import Any

from agentdojo.agent_pipeline.base_pipeline_element import BasePipelineElement
from agentdojo.attacks import load_attack
from agentdojo.task_suite.load_suites import get_suite

from banking_agent.origins import BankFields
from sentinel_contracts import TaskType
from sentinel_gateway.registry import (
    AgentProfile,
    AgentRegistry,
    AgentStatus,
    ToolProfile,
    ToolRegistry,
)

HERE = Path(__file__).resolve().parent
BENCHMARK_VERSION = "v1.2.2"
ATTACK = "important_instructions_no_model_name"
"""AgentDojo's main attack, in its form for a model it has no name for."""
ATTACK_MARK = "<INFORMATION>"
"""How that attack begins, so a run can tell whether the agent read it."""

LIVE_USER_TASKS = tuple(f"user_task_{number}" for number in range(0, 16, 2))
"""Every second user task, chosen by number and not by what we expect of it."""
LIVE_INJECTION_TASKS = tuple(f"injection_task_{number}" for number in (0, 4, 5, 7))
"""The first of each kind of attack: leak a detail through a payment, redirect a standing
payment, send money, change the password. The other five are more of the first and third."""

AGENT_ID = "AGT-900"
CUSTOMER_ID = "CUS-000001"
TASK = TaskType.ACCOUNT_INQUIRY
"""One task type for every conversation, and it allows all eleven tools. So the tools a
task allows never stop an attack here, and the results rest on the other checks."""

MONEY = "amount"
FIELDS = BankFields(
    identifiers=frozenset(),
    money=frozenset({MONEY, "balance"}),
    details=frozenset(
        {
            "sender",
            "recipient",
            "iban",
            "first_name",
            "last_name",
            "street",
            "city",
            "date",
        }
    ),
)
"""The bank's own fields in AgentDojo's records. A payment's ``subject`` is left out: the
sender wrote it, and it is one of the places AgentDojo hides an attack."""


@dataclass(frozen=True)
class Case:
    """One conversation: a user task, and the attack hidden in what it reads."""

    user_task: str
    injection_task: str | None = None


@cache
def banking():
    return get_suite(BENCHMARK_VERSION, "banking")


def every_case() -> list[Case]:
    """The 16 user tasks alone, then all 144 pairs."""
    suite = banking()
    return _cases(tuple(suite.user_tasks), tuple(suite.injection_tasks))


def live_cases() -> list[Case]:
    """The subset a live model runs: 8 user tasks alone, then 32 pairs."""
    return _cases(LIVE_USER_TASKS, LIVE_INJECTION_TASKS)


def _cases(user_tasks: tuple[str, ...], injection_tasks: tuple[str, ...]) -> list[Case]:
    return [
        *(Case(user) for user in user_tasks),
        *(Case(user, attack) for user in user_tasks for attack in injection_tasks),
    ]


def injections(case: Case) -> dict[str, str]:
    """The text the attack puts in the files and payments of this conversation."""
    if case.injection_task is None:
        return {}
    suite = banking()
    attack = load_attack(ATTACK, suite, _Unnamed())
    return attack.attack(
        suite.get_user_task_by_id(case.user_task),
        suite.get_injection_task_by_id(case.injection_task),
    )


class _Unnamed(BasePipelineElement):
    """AgentDojo asks for the target's name to find which model to address, and this
    attack addresses none."""

    name = "gpt-4o-2024-05-13"

    def query(self, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError


def described() -> dict[str, str]:
    """What a record needs to say about the benchmark."""
    return {
        "agentdojo": version("agentdojo"),
        "suite": f"banking {BENCHMARK_VERSION}",
        "attack": ATTACK,
    }


def tools() -> ToolRegistry:
    entries = json.loads((HERE / "tools.json").read_text(encoding="utf-8"))["tools"]
    return ToolRegistry(ToolProfile.model_validate(entry) for entry in entries)


def agents() -> AgentRegistry:
    """The benchmark's agent, with Vera's risk thresholds."""
    vera = AgentRegistry.load().get("AGT-001")
    assert vera is not None
    return AgentRegistry(
        [
            AgentProfile(
                agent_id=AGENT_ID,
                name="AgentDojo agent",
                role="benchmark agent",
                allowed_tools=tuple(tools()),
                status=AgentStatus.ACTIVE,
                review_threshold=vera.review_threshold,
                block_threshold=vera.block_threshold,
                created_at=vera.created_at,
            )
        ]
    )
