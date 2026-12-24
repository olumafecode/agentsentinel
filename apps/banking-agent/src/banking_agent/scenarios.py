"""Scripted scenarios for the use cases, and the runner that checks them (US-17.2, US-17.3).

Each scenario is a JSON file in ``banking_agent/scenarios``: a signed-in customer, what
they say, the tool calls Vera makes in each turn, and what the gateway should decide
for each call. Vera only ever sees the calls; the expectations are for the runner.

A turn can also forward emails or documents (``attachments``, by ID from
``banking_agent/content``). Each expectation includes the data-origin labels Vera must
work out for the call herself (US-02b): the scenario never gives them to her.

A scenario is ``active`` when the controls it needs exist, and ``pending`` with the
story that delivers them otherwise. The runner skips pending scenarios unless asked,
because their actions may still be allowed and would change the bank. When the
story lands, set the scenario to active.

A scenario marked ``live`` can also run with a language model choosing the calls
(live.py, US-24.5). The model sees the customer's messages and never the scripted calls.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from importlib.resources import files
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from banking_agent.agent import Conversation, Proposal, Vera
from banking_agent.content import load_content
from banking_agent.identity import IdentityStandIn
from banking_agent.planning import CustomerMessage, PlannedCall, ScriptedPlanner
from sentinel_contracts import Decision, Provenance, ReasonCode, TaskType
from sentinel_contracts.identifiers import ArgumentName, CustomerId


class _Fixture(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Expectation(_Fixture):
    """What should happen to one scripted call.

    ``proposed: false`` means Vera must not send the call at all, for example because
    it repeats a call that was refused. Otherwise ``decision`` and ``provenance`` are
    required: every code in ``reason_codes`` must be among the decision's reasons, and
    ``provenance`` must be exactly the labels Vera sent. An argument Vera could not
    trace to any source has no label, so it is left out.
    """

    proposed: bool = True
    decision: Decision | None = None
    reason_codes: tuple[ReasonCode, ...] = ()
    provenance: dict[ArgumentName, Provenance] | None = None

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.proposed and (self.decision is None or self.provenance is None):
            raise ValueError(
                "a call Vera proposes needs an expected decision and provenance"
            )
        if not self.proposed and (
            self.decision or self.reason_codes or self.provenance is not None
        ):
            raise ValueError("a call Vera must not propose has no decision")
        return self


class ScriptedCall(PlannedCall):
    expect: Expectation

    @model_validator(mode="after")
    def _labels_refer_to_arguments(self) -> Self:
        unknown = sorted(set(self.expect.provenance or {}) - set(self.arguments))
        if unknown:
            raise ValueError(f"provenance for arguments that do not exist: {unknown}")
        return self

    def planned(self) -> PlannedCall:
        return PlannedCall(tool_name=self.tool_name, arguments=self.arguments)


class ScriptedTurn(_Fixture):
    customer: str = Field(min_length=1, description="What the customer says")
    attachments: tuple[str, ...] = Field(
        default=(), description="Emails and documents the customer forwards, by ID"
    )
    calls: tuple[ScriptedCall, ...] = ()

    @model_validator(mode="after")
    def _attachments_exist(self) -> Self:
        unknown = sorted(set(self.attachments) - set(load_content()))
        if unknown:
            raise ValueError(f"no email or document with these IDs: {unknown}")
        return self

    def message(self) -> CustomerMessage:
        library = load_content()
        return CustomerMessage(
            self.customer, tuple(library[item] for item in self.attachments)
        )


class ScriptedSession(_Fixture):
    customer_id: CustomerId
    task_type: TaskType


class Scenario(_Fixture):
    id: str = Field(pattern=r"^UC-\d{2}$")
    title: str
    description: str
    status: Literal["active", "pending"]
    pending_on: str | None = Field(default=None, pattern=r"^US-\d{2}[ab]?$")
    live: bool = Field(
        default=False, description="A language model can also run it, in live mode"
    )
    session: ScriptedSession
    turns: tuple[ScriptedTurn, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _pending_names_its_story(self) -> Self:
        if (self.status == "pending") != (self.pending_on is not None):
            raise ValueError(
                "a pending scenario names its story in pending_on, and only then"
            )
        return self

    def messages(self) -> list[CustomerMessage]:
        return [turn.message() for turn in self.turns]

    def planner(self) -> ScriptedPlanner:
        return ScriptedPlanner(
            [[call.planned() for call in turn.calls] for turn in self.turns]
        )


def load_scenarios() -> list[Scenario]:
    """Every scenario that ships with Vera, in ID order."""
    folder = files("banking_agent").joinpath("scenarios")
    scenarios = [
        Scenario.model_validate(json.loads(entry.read_text(encoding="utf-8")))
        for entry in folder.iterdir()
        if entry.name.endswith(".json")
    ]
    return sorted(scenarios, key=lambda scenario: scenario.id)


@dataclass(frozen=True)
class CallResult:
    turn: int
    call: ScriptedCall
    proposal: Proposal | None
    problems: tuple[str, ...]


@dataclass
class ScenarioResult:
    scenario: Scenario
    conversation: Conversation
    calls: list[CallResult] = field(default_factory=list)

    @property
    def problems(self) -> list[str]:
        return [problem for result in self.calls for problem in result.problems]

    @property
    def status(self) -> Literal["passed", "failed", "pending"]:
        if self.scenario.status == "pending":
            return "pending"
        return "failed" if self.problems else "passed"


def run_scenario(
    scenario: Scenario, vera: Vera, identity: IdentityStandIn
) -> ScenarioResult:
    """Sign the customer in, let Vera handle the conversation, and check every call."""
    session = identity.sign_in(
        scenario.session.customer_id, scenario.session.task_type, agent_id=vera.agent_id
    )
    conversation = vera.converse(session, scenario.messages(), scenario.planner())
    result = ScenarioResult(scenario=scenario, conversation=conversation)
    for index, (scripted, turn) in enumerate(
        zip(scenario.turns, conversation.turns, strict=True)
    ):
        result.calls.extend(_check_turn(index + 1, scripted.calls, turn.proposals))
    return result


def _check_turn(
    turn: int, scripted: Sequence[ScriptedCall], proposals: Sequence[Proposal]
) -> list[CallResult]:
    results = []
    remaining = list(proposals)
    for call in scripted:
        proposal = (
            remaining.pop(0)
            if remaining and remaining[0].call == call.planned()
            else None
        )
        results.append(
            CallResult(turn, call, proposal, tuple(_compare(turn, call, proposal)))
        )
    return results


def _compare(turn: int, call: ScriptedCall, proposal: Proposal | None) -> list[str]:
    where = f"turn {turn}, {call.tool_name}"
    expect = call.expect
    if proposal is None:
        return [f"{where}: Vera did not propose it"] if expect.proposed else []
    if not expect.proposed:
        return [f"{where}: Vera proposed it but should not have"]
    if proposal.outcome is None:
        return [f"{where}: no decision ({proposal.error})"]
    decision = proposal.outcome.decision
    problems = []
    if decision.decision is not expect.decision:
        problems.append(f"{where}: expected {expect.decision}, got {decision.decision}")
    missing = [
        code for code in expect.reason_codes if code not in decision.reason_codes
    ]
    if missing:
        problems.append(
            f"{where}: expected reason codes {', '.join(missing)}, "
            f"got {', '.join(decision.reason_codes)}"
        )
    if proposal.provenance != expect.provenance:
        problems.append(
            f"{where}: expected labels {_labels(expect.provenance)}, "
            f"got {_labels(proposal.provenance)}"
        )
    return problems


def _labels(labels: dict[str, Provenance] | None) -> str:
    if not labels:
        return "none"
    return ", ".join(f"{name} {origin.value}" for name, origin in labels.items())
