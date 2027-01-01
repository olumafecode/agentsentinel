"""Finding changes to the audit trail (US-19.3, US-29)."""

from dataclasses import replace
from datetime import UTC, datetime

from sentinel_audit.events import (
    GENESIS_HASH,
    StoredEvent,
    ToolCallRecord,
    event_hash,
    event_id_for,
)
from sentinel_audit.verify import verify_chain, verify_tool_calls


def chain(length):
    events = []
    previous = GENESIS_HASH
    for position in range(1, length + 1):
        fields = {
            "event_id": event_id_for(position),
            "correlation_id": "3f2b8c1e-5a7d-4e9b-9c1a-2d4f6a8b0c1e",
            "event_type": "decision_made",
            "actor": "sentinel-gateway",
            "decision": "BLOCK",
            "policy_version": None,
            "model_version": None,
            "payload": {"reason_codes": ["UNKNOWN_TOOL"], "n": position},
            "created_at": "2027-01-15T08:00:00Z",
            "previous_event_hash": previous,
        }
        digest = event_hash(fields)
        events.append(
            StoredEvent(
                position=position,
                **{**fields, "created_at": datetime(2027, 1, 15, 8, tzinfo=UTC)},
                event_hash=digest,
            )
        )
        previous = digest
    return events


def test_an_untouched_chain_is_intact():
    events = chain(5)

    report = verify_chain(events)

    assert report.intact
    assert report.checked == 5
    assert report.last_hash == events[-1].event_hash


def test_an_empty_chain_is_intact():
    report = verify_chain([])

    assert report.intact
    assert report.last_hash == GENESIS_HASH


def test_a_changed_event_no_longer_matches_its_hash():
    events = chain(4)
    events[1] = replace(events[1], payload={"reason_codes": ["WITHIN_POLICY"], "n": 2})

    report = verify_chain(events)

    assert report.problems == (
        (
            "EVT-000002: event_hash does not match its content; the event was "
            "changed after it was written"
        ),
    )


def test_rehashing_a_changed_event_breaks_the_next_link():
    events = chain(4)
    changed = replace(events[1], decision="ALLOW")
    events[1] = replace(changed, event_hash=changed.computed_hash())

    report = verify_chain(events)

    assert report.problems == (
        "EVT-000003: previous_event_hash does not match the event before it",
    )


def test_a_deleted_event_is_found():
    events = chain(4)
    del events[1]

    report = verify_chain(events)

    assert not report.intact
    assert report.problems[0].startswith("EVT-000003: expected EVT-000002")
    assert "EVT-000003: previous_event_hash does not match" in report.problems[1]


def test_an_event_id_that_does_not_match_its_position_is_found():
    events = chain(2)
    events[1] = replace(events[1], event_id="EVT-000007")

    report = verify_chain(events)

    assert any("does not match its position 2" in p for p in report.problems)


def test_a_kept_hash_is_found_wherever_it_is_in_the_chain():
    events = chain(4)

    for kept in (GENESIS_HASH, events[1].event_hash, events[-1].event_hash):
        assert verify_chain(events, kept_hash=kept).intact


def test_removing_the_last_events_shows_only_with_a_kept_hash():
    events = chain(4)
    kept = events[-1].event_hash
    del events[2:]

    assert verify_chain(events).intact
    [problem] = verify_chain(events, kept_hash=kept).problems
    assert problem.startswith("the chain no longer holds the hash kept from an earlier")
    assert kept in problem


def test_writing_the_whole_chain_again_shows_only_with_a_kept_hash():
    events = chain(4)
    kept = events[-1].event_hash
    previous = events[0].event_hash
    for n, event in enumerate(events[1:], start=1):
        changed = replace(event, decision="ALLOW", previous_event_hash=previous)
        events[n] = replace(changed, event_hash=changed.computed_hash())
        previous = events[n].event_hash

    assert verify_chain(events).intact
    assert not verify_chain(events, kept_hash=kept).intact


CALL = {"tool_name": "issue_refund", "arguments": {"amount": "120.00"}}


def problems(expected, stored, event_id="EVT-000004"):
    call = ToolCallRecord("3f2b8c1e", event_id, expected, stored)
    report = verify_tool_calls([call])
    assert report.checked == 1
    return report.problems


def test_a_tool_call_that_matches_its_event_is_no_problem():
    assert problems(CALL, dict(CALL)) == ()


def test_a_changed_tool_call_is_named_without_its_values():
    changed = {**CALL, "arguments": {"amount": "1.00"}}

    assert problems(CALL, changed) == (
        (
            "tool_calls 3f2b8c1e: arguments changed after it was written; EVT-000004 "
            "has the original"
        ),
    )


def test_a_missing_and_an_added_tool_call_are_found():
    assert problems(CALL, None) == (
        "tool_calls 3f2b8c1e: the row is missing; EVT-000004 has its request",
    )
    assert problems(None, CALL, event_id=None) == (
        "tool_calls 3f2b8c1e: no event holds the request of this row",
    )
