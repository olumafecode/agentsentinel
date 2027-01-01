"""Command line for the audit trail.

python -m sentinel_audit migrate        Create or update the audit schema and the gateway's role
python -m sentinel_audit verify-chain   Check every link in the hash chain, and the tool calls
python -m sentinel_audit completeness   Check that every action has a complete trail
python -m sentinel_audit timeline ID    Print one action's timeline and check the chain

migrate reads AUDIT_ADMIN_DATABASE_URL and AUDIT_GATEWAY_DB_PASSWORD, and
AUDIT_READER_DB_PASSWORD if it is set, for the read-only role the dashboard uses. The
other three read AUDIT_DATABASE_URL and need only read access. Each exits with 1 when
it finds a problem, so CI and scripts can rely on the exit code.

verify-chain prints the latest hash. Keep it outside the database and give it to a later
check as --kept-hash: if the chain no longer holds it, events were removed from the end
or the whole chain was written again, which the links alone cannot show.

timeline prints the action's timeline as JSON on standard output, the same timeline
the dashboard serves (ADR-025), and reports the chain check on standard error, so the
JSON can be saved on its own.
"""

import argparse
import os
import re
import sys
from collections.abc import Sequence

import psycopg

from sentinel_audit.completeness import check_completeness
from sentinel_audit.migrate import migrate
from sentinel_audit.store import AuditStore
from sentinel_audit.verify import verify_chain, verify_tool_calls
from sentinel_contracts import build_timeline


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m sentinel_audit", description=__doc__
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate", help="create or update the audit schema and role")
    verify = commands.add_parser("verify-chain", help="check every link in the chain")
    verify.add_argument(
        "--kept-hash",
        type=_hash,
        metavar="HASH",
        help="the latest hash of an earlier check, which the chain must still hold",
    )
    complete = commands.add_parser(
        "completeness", help="check that every action has a complete trail"
    )
    complete.add_argument(
        "--correlation-id",
        action="append",
        default=[],
        metavar="ID",
        help="an action that must be present; repeat for several",
    )
    timeline = commands.add_parser(
        "timeline", help="print one action's timeline and check the chain"
    )
    timeline.add_argument("correlation_id", metavar="CORRELATION_ID")
    for command in (verify, complete, timeline):
        command.add_argument(
            "--database-url",
            default=os.environ.get("AUDIT_DATABASE_URL"),
            help="default: AUDIT_DATABASE_URL",
        )

    args = parser.parse_args(argv)
    try:
        if args.command == "migrate":
            return _migrate()
        if not args.database_url:
            print("AUDIT_DATABASE_URL is not set in this terminal.", file=sys.stderr)
            return 2
        store = AuditStore.connect(args.database_url, max_connections=1, wait=True)
        try:
            if args.command == "verify-chain":
                return _verify(store, args.kept_hash)
            if args.command == "timeline":
                return _timeline(store, args.correlation_id)
            return _completeness(store, args.correlation_id)
        finally:
            store.close()
    except psycopg.Error as exc:
        print(f"The database refused or could not be reached: {exc}", file=sys.stderr)
        return 2


def _migrate() -> int:
    admin_url = os.environ.get("AUDIT_ADMIN_DATABASE_URL")
    password = os.environ.get("AUDIT_GATEWAY_DB_PASSWORD")
    if not admin_url or not password:
        print(
            "AUDIT_ADMIN_DATABASE_URL and AUDIT_GATEWAY_DB_PASSWORD must both be set.",
            file=sys.stderr,
        )
        return 2
    try:
        applied = migrate(
            admin_url, password, os.environ.get("AUDIT_READER_DB_PASSWORD") or None
        )
    except ValueError as exc:
        print(f"Cannot migrate: {exc}", file=sys.stderr)
        return 2
    if applied:
        print(f"Applied {len(applied)} migration(s): {', '.join(applied)}")
    else:
        print("The audit schema is already up to date.")
    return 0


def _hash(text: str) -> str:
    text = text.strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", text):
        raise argparse.ArgumentTypeError("a hash has 64 characters, 0 to 9 and a to f")
    return text


def _verify(store: AuditStore, kept_hash: str | None) -> int:
    chain = verify_chain(store.events(), kept_hash=kept_hash)
    state = "intact" if chain.intact else "broken"
    print(f"Checked {chain.checked} events: the chain is {state}.")
    for problem in chain.problems:
        print(f"  {problem}")
    calls = verify_tool_calls(store.tool_calls())
    state = "do not all match" if calls.problems else "match"
    print(f"Checked {calls.checked} tool calls: they {state} the chain's requests.")
    for problem in calls.problems:
        print(f"  {problem}")
    if chain.problems or calls.problems:
        return 1
    print(f"Latest hash: {chain.last_hash}")
    return 0


def _completeness(store: AuditStore, expected: list[str]) -> int:
    report = check_completeness(store.events(), expected=expected)
    print(
        f"{report.actions} actions, {report.complete} with a complete audit trail "
        f"({report.ratio:.1%})."
    )
    for trail in report.incomplete:
        print(f"  {trail.correlation_id}: {'; '.join(trail.problems)}")
    return 0 if report.ok else 1


def _timeline(store: AuditStore, correlation_id: str) -> int:
    correlation_id = correlation_id.strip().lower()
    found = build_timeline(correlation_id, store.events(correlation_id=correlation_id))
    if found is None:
        print(f"No audit events for {correlation_id}.", file=sys.stderr)
        return 1
    print(found.model_dump_json(indent=2))
    # The trail only grows, so every event read above is in the chain read now.
    report = verify_chain(store.events())
    events = len({step.event_id for step in found.steps})
    if report.intact:
        print(
            f"Checked {report.checked} events, the timeline's {events} among them:"
            " the chain is intact.",
            file=sys.stderr,
        )
        return 0
    print(f"Checked {report.checked} events: the chain is broken.", file=sys.stderr)
    for problem in report.problems:
        print(f"  {problem}", file=sys.stderr)
    return 1
