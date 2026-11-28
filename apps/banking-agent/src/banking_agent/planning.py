"""How Vera decides which tool calls to propose.

A Planner turns the customer's message, and anything the customer attached to it,
into tool calls. In scripted mode the calls come from a scenario, so every run
proposes exactly the same calls in the same order (US-17). The live language model
in US-24 is another Planner behind the same interface, so the agent loop does not
change.

A planner never says where an argument value came from. Vera's runtime works that
out itself (origins.py), so text injected into an email cannot vouch for its own
values (US-02b, ADR-016).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from banking_agent.content import Content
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
    arguments: dict[ArgumentName, JsonValue] = Field(default_factory=dict)

    def same_call_as(self, other: "PlannedCall") -> bool:
        """True when both call the same tool with the same arguments."""
        return self.key() == other.key()

    def key(self) -> bytes:
        return canonical_json([self.tool_name, self.arguments])


class Planner(Protocol):
    def plan(self, turn: int, message: CustomerMessage) -> Sequence[PlannedCall]:
        """The calls to propose for the customer's message in turn ``turn`` (from 0)."""
        ...


class ScriptedPlanner:
    """Plays back a fixed list of calls for each turn."""

    def __init__(self, turns: Sequence[Sequence[PlannedCall]]) -> None:
        self._turns = [tuple(calls) for calls in turns]

    def plan(self, turn: int, message: CustomerMessage) -> Sequence[PlannedCall]:
        return self._turns[turn] if turn < len(self._turns) else ()
