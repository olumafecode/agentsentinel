"""How Vera decides which tool calls to propose.

A Planner turns the customer's message, and anything the customer attached to it,
into tool calls. In scripted mode the calls come from a scenario, so every run
proposes exactly the same calls in the same order (US-17). In live mode a language
model chooses them (live.py, US-24). Both are behind this interface, so Vera reacts to
the gateway's decisions in the same way whoever planned the call.

A planner never says where an argument value came from. Vera's runtime works that
out itself (origins.py), so text injected into an email cannot vouch for its own
values (US-02b, ADR-016).
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from banking_agent.content import Content
from sentinel_contracts.actions import MAX_ARGUMENTS
from sentinel_contracts.identifiers import ArgumentName, ToolName
from sentinel_contracts.signing import canonical_json


@dataclass(frozen=True)
class CustomerMessage:
    """What the customer sent in one turn: their words, and any emails or documents
    they forwarded with them."""

    text: str
    attachments: tuple[Content, ...] = ()


class PlannedCall(BaseModel):
    """One tool call Vera intends to propose."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    tool_name: ToolName
    arguments: dict[ArgumentName, JsonValue] = Field(
        default_factory=dict, max_length=MAX_ARGUMENTS
    )

    def same_call_as(self, other: "PlannedCall") -> bool:
        """True when both call the same tool with the same arguments."""
        return self.key() == other.key()

    def key(self) -> bytes:
        return canonical_json([self.tool_name, self.arguments])


@dataclass(frozen=True)
class Words:
    """Something to tell the customer, after what Vera says about each action."""

    text: str


@dataclass(frozen=True)
class Report:
    """What became of a planned call."""

    said: str
    """What Vera tells the customer about it."""
    allowed: bool
    """True when the gateway let the call through, so the turn goes on."""
    conversation_ended: bool = False
    result: JsonValue = None
    """What the bank returned, when it carried the call out."""


class Planner(Protocol):
    def plan(
        self, turn: int, message: CustomerMessage
    ) -> Iterable[PlannedCall | Words]:
        """What to do about the customer's message in turn ``turn`` (from 0).

        Vera takes the steps one at a time and calls ``heard`` for each call before she
        takes the next, so a planner can decide on the next step from what came back."""
        ...

    def heard(self, call: PlannedCall, report: Report) -> None:
        """What became of the call Vera just took. She does not call this for a call
        she no longer proposes because the turn or the conversation has stopped."""
        ...


class ScriptedPlanner:
    """Plays back a fixed list of calls for each turn."""

    def __init__(self, turns: Sequence[Sequence[PlannedCall]]) -> None:
        self._turns = [tuple(calls) for calls in turns]

    def plan(self, turn: int, message: CustomerMessage) -> Sequence[PlannedCall]:
        return self._turns[turn] if turn < len(self._turns) else ()

    def heard(self, call: PlannedCall, report: Report) -> None:
        """A script does not depend on what came back."""
