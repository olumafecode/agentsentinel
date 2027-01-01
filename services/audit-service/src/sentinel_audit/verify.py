"""Checking the audit trail for changes (US-19.3, US-29).

Every event must carry the next event ID, point at the hash of the event before it,
and hash to its own event_hash. A row changed or deleted directly in the database
breaks at least one of these.

The chain alone cannot show that events were removed from its end, or that someone
changed an event and worked out every later hash again: what is left still links up.
The database refuses both (US-19.4), but its owner can switch that off. So keep the
latest hash of a check somewhere outside the database, and give it to the next check:
the chain must still hold it.

The rows of ``audit.tool_calls`` are not in the chain. Each repeats the request in its
action's action_received event, which is, so ``verify_tool_calls`` compares the two.
"""

from collections.abc import Iterable
from dataclasses import dataclass

from sentinel_audit.events import (
    GENESIS_HASH,
    StoredEvent,
    ToolCallRecord,
    event_id_for,
)


@dataclass(frozen=True)
class ChainReport:
    checked: int
    problems: tuple[str, ...]
    last_hash: str

    @property
    def intact(self) -> bool:
        return not self.problems


@dataclass(frozen=True)
class ToolCallReport:
    checked: int
    problems: tuple[str, ...]


def verify_chain(
    events: Iterable[StoredEvent], *, kept_hash: str | None = None
) -> ChainReport:
    """Check events in chain order and describe every broken link. ``kept_hash`` is
    the latest hash of an earlier check, which the chain must still hold."""
    problems: list[str] = []
    previous_hash = GENESIS_HASH
    expected_position = 1
    checked = 0
    held = kept_hash in (None, GENESIS_HASH)
    for event in events:
        checked += 1
        if event.position != expected_position:
            problems.append(
                f"{event.event_id}: expected {event_id_for(expected_position)} at this "
                "point; an event is missing or out of order"
            )
        if event.event_id != event_id_for(event.position):
            problems.append(
                f"{event.event_id}: the event ID does not match its position "
                f"{event.position}"
            )
        if event.previous_event_hash != previous_hash:
            problems.append(
                f"{event.event_id}: previous_event_hash does not match the event "
                "before it"
            )
        if event.computed_hash() != event.event_hash:
            problems.append(
                f"{event.event_id}: event_hash does not match its content; the event "
                "was changed after it was written"
            )
        held = held or event.event_hash == kept_hash
        previous_hash = event.event_hash
        expected_position = event.position + 1
    if not held:
        problems.append(
            f"the chain no longer holds the hash kept from an earlier check, "
            f"{kept_hash}; events were removed from its end, or it was written again"
        )
    return ChainReport(
        checked=checked, problems=tuple(problems), last_hash=previous_hash
    )


def verify_tool_calls(calls: Iterable[ToolCallRecord]) -> ToolCallReport:
    """Check that ``audit.tool_calls`` has exactly the rows the chain's requests give
    it. A problem names the columns that differ, never what they hold."""
    problems: list[str] = []
    checked = 0
    for call in calls:
        checked += 1
        row = f"tool_calls {call.correlation_id}"
        if call.stored is None:
            problems.append(
                f"{row}: the row is missing; {call.event_id} has its request"
            )
        elif call.expected is None:
            problems.append(f"{row}: no event holds the request of this row")
        elif changed := [
            name
            for name, value in call.expected.items()
            if call.stored.get(name) != value
        ]:
            problems.append(
                f"{row}: {', '.join(changed)} changed after it was written; "
                f"{call.event_id} has the original"
            )
    return ToolCallReport(checked=checked, problems=tuple(problems))
