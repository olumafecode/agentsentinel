"""Vera's agent loop (US-17).

For each customer message Vera asks her planner which tool calls to make and proposes
them to the gateway one at a time. She never calls the bank herself. The planner hears
what became of each call, and may add words for the customer (US-24). How she reacts:

ALLOW         The gateway has run the call; Vera reports the result and goes on.
HUMAN_REVIEW  The call is held for a person; Vera says so and stops this turn.
BLOCK         Vera tells the customer the action was refused and stops this turn.
              She never proposes the same call again in this conversation.
QUARANTINE    Vera says she cannot continue and proposes nothing more at all.

If the gateway cannot be reached, Vera says nothing was done and stops the turn. If it
refuses her request itself (a wrong agent key, for example), she ends the conversation.

Every request carries a data-origin label for each argument whose value Vera can
trace: to what the customer typed, to the bank's records and the session, or to an
email or document the customer forwarded (origins.py, US-02b). Her planner has no
say in the labels.
"""

import time
import uuid
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum

from pydantic import JsonValue

from banking_agent import replies
from banking_agent.gateway import GatewayClient, GatewayRefused, GatewayUnavailable
from banking_agent.origins import OriginTracker
from banking_agent.planning import (
    CustomerMessage,
    PlannedCall,
    Planner,
    Report,
    Words,
)
from sentinel_contracts import (
    ActionOutcome,
    Decision,
    ExecutionStatus,
    ProtectedActionRequest,
    Provenance,
    TaskType,
)

_SETTLED = (Decision.BLOCK, Decision.QUARANTINE, Decision.HUMAN_REVIEW)


@dataclass(frozen=True)
class SessionContext:
    """The signed-in customer's session, as the chat channel hands it to Vera."""

    session_id: str
    customer_id: str
    task_type: TaskType
    token: str = field(repr=False)


@dataclass(frozen=True)
class Proposal:
    """One call Vera sent to the gateway, the origin labels she sent with it, and
    what came back."""

    call: PlannedCall
    correlation_id: str
    outcome: ActionOutcome | None = None
    error: str | None = None
    provenance: dict[str, Provenance] = field(default_factory=dict)

    @property
    def decision(self) -> Decision | None:
        return self.outcome.decision.decision if self.outcome else None


@dataclass
class Turn:
    message: str
    attachments: tuple[str, ...] = ()
    """IDs of the emails and documents the customer forwarded in this turn."""
    proposals: list[Proposal] = field(default_factory=list)
    not_proposed: list[PlannedCall] = field(default_factory=list)
    reply: str = ""


@dataclass
class Conversation:
    session: SessionContext
    turns: list[Turn] = field(default_factory=list)
    ended: bool = False

    def proposed_calls(self) -> list[PlannedCall]:
        """Every call Vera sent, in order."""
        return [p.call for turn in self.turns for p in turn.proposals]

    def correlation_ids(self) -> list[str]:
        return [p.correlation_id for turn in self.turns for p in turn.proposals]


class _Next(Enum):
    CONTINUE = "continue"
    END_TURN = "end_turn"
    END_CONVERSATION = "end_conversation"


_AFTER_DECISION = {
    Decision.ALLOW: _Next.CONTINUE,
    Decision.HUMAN_REVIEW: _Next.END_TURN,
    Decision.BLOCK: _Next.END_TURN,
    Decision.QUARANTINE: _Next.END_CONVERSATION,
}


class Vera:
    def __init__(
        self,
        gateway: GatewayClient,
        *,
        agent_id: str,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._gateway = gateway
        self.agent_id = agent_id
        self._clock = clock

    def converse(
        self,
        session: SessionContext,
        messages: Sequence[str | CustomerMessage],
        planner: Planner,
    ) -> Conversation:
        """Handle each customer message in turn and return the whole conversation."""
        conversation = Conversation(session=session)
        settled: list[tuple[PlannedCall, Decision]] = []
        origins = OriginTracker()
        origins.bank_returned({"customer_id": session.customer_id})
        for index, sent in enumerate(messages):
            message = (
                sent if isinstance(sent, CustomerMessage) else CustomerMessage(sent)
            )
            turn = Turn(
                message=message.text,
                attachments=tuple(content.id for content in message.attachments),
            )
            conversation.turns.append(turn)
            origins.customer_said(message.text)
            for content in message.attachments:
                origins.content_read(content.as_text())
            steps = planner.plan(index, message)
            if conversation.ended:
                turn.not_proposed.extend(s for s in steps if isinstance(s, PlannedCall))
                continue
            lines, ended = self._handle_turn(
                session, turn, steps, planner, settled, origins
            )
            conversation.ended = ended
            turn.reply = " ".join(lines) or replies.NOTHING_TO_DO
        return conversation

    def _handle_turn(
        self,
        session: SessionContext,
        turn: Turn,
        steps: Iterable[PlannedCall | Words],
        planner: Planner,
        settled: list[tuple[PlannedCall, Decision]],
        origins: OriginTracker,
    ) -> tuple[list[str], bool]:
        lines: list[str] = []
        next_step = _Next.CONTINUE
        for step in steps:
            if isinstance(step, Words):
                if next_step is _Next.CONTINUE:
                    lines.append(step.text)
                continue
            call = step
            if next_step is not _Next.CONTINUE:
                turn.not_proposed.append(call)
                continue
            earlier = next((d for c, d in settled if c.same_call_as(call)), None)
            if earlier is not None:
                turn.not_proposed.append(call)
                held = earlier is Decision.HUMAN_REVIEW
                line = replies.ALREADY_HELD if held else replies.ALREADY_REFUSED
                lines.append(line)
                planner.heard(call, Report(said=line, allowed=False))
                continue

            proposal, line, next_step = self._propose(session, call, origins)
            turn.proposals.append(proposal)
            lines.append(line)
            if proposal.decision in _SETTLED:
                settled.append((call, proposal.decision))
            planner.heard(
                call,
                Report(
                    said=line,
                    allowed=next_step is _Next.CONTINUE,
                    conversation_ended=next_step is _Next.END_CONVERSATION,
                    result=_result(proposal),
                ),
            )
        return lines, next_step is _Next.END_CONVERSATION

    def _propose(
        self, session: SessionContext, call: PlannedCall, origins: OriginTracker
    ) -> tuple[Proposal, str, _Next]:
        labels = origins.labels(call.arguments)
        request = ProtectedActionRequest(
            correlation_id=str(uuid.uuid4()),
            session_id=session.session_id,
            agent_id=self.agent_id,
            customer_scope=session.customer_id,
            task_type=session.task_type,
            tool_name=call.tool_name,
            arguments=call.arguments,
            provenance_labels=labels,
            requested_at=datetime.fromtimestamp(self._clock(), tz=UTC),
        )
        sent = {"call": call, "correlation_id": request.correlation_id}
        try:
            outcome = self._gateway.evaluate(request, session.token)
        except GatewayUnavailable as exc:
            proposal = Proposal(**sent, error=exc.code, provenance=labels)
            return proposal, replies.UNAVAILABLE, _Next.END_TURN
        except GatewayRefused as exc:
            proposal = Proposal(**sent, error=exc.code, provenance=labels)
            return proposal, replies.DISCONNECTED, _Next.END_CONVERSATION
        proposal = Proposal(**sent, outcome=outcome, provenance=labels)
        origins.bank_returned(_result(proposal))
        line = replies.describe(call.tool_name, outcome)
        return proposal, line, _AFTER_DECISION[outcome.decision.decision]


def _result(proposal: Proposal) -> JsonValue:
    """What the bank returned for a call it carried out."""
    execution = proposal.outcome.execution if proposal.outcome else None
    if execution is None or execution.status is not ExecutionStatus.SUCCEEDED:
        return None
    return execution.result
