"""Runs in the audit container and tampers with a copy of the audit trail.

attack.py starts it there and reads the result, one line of JSON. It copies the trail
into a database of its own, attacks that, and drops it at the end, so the real trail is
only read. Each attack starts from a fresh copy, and ``verify-chain``, the command an
auditor runs, has to report it.
"""

import contextlib
import io
import json
import os

import psycopg
from psycopg import errors, sql
from psycopg.conninfo import make_conninfo

from sentinel_audit.cli import main as audit
from sentinel_audit.events import event_hash
from sentinel_audit.migrate import GATEWAY_ROLE, migrate
from sentinel_audit.store import AuditStore

COPY = "attack_copy"
TABLES = ("audit.events", "audit.tool_calls")
TO_ALLOW = "UPDATE audit.events SET decision = 'ALLOW' WHERE position = %s"


class Copy:
    def __init__(self, admin_url: str) -> None:
        password = os.environ["AUDIT_GATEWAY_DB_PASSWORD"]
        self.source = admin_url
        self.owner = make_conninfo(admin_url, dbname=COPY)
        self.gateway = make_conninfo(self.owner, user=GATEWAY_ROLE, password=password)
        # Roles belong to the whole server, so both passwords are given: without the
        # reader's, its sign-in would be taken away from the dashboard too.
        migrate(self.owner, password, os.environ["AUDIT_READER_DB_PASSWORD"])

    def fill(self) -> None:
        """Put the trail as it is now into the copy, with its guards on."""
        self.guards("DISABLE")
        with (
            psycopg.connect(self.source) as source,
            psycopg.connect(self.owner) as copy,
        ):
            source.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            for table in TABLES:
                copy.execute(f"TRUNCATE {table}")
                with (
                    source.cursor().copy(f"COPY {table} TO STDOUT") as rows,
                    copy.cursor().copy(f"COPY {table} FROM STDIN") as into,
                ):
                    for block in rows:
                        into.write(block)
        self.guards("ENABLE")

    def guards(self, state: str) -> None:
        with psycopg.connect(self.owner) as copy:
            for table in TABLES:
                copy.execute(f"ALTER TABLE {table} {state} TRIGGER USER")

    def run(self, statement: str, *values: object, url: str | None = None) -> int:
        with psycopg.connect(url or self.owner) as copy:
            return copy.execute(statement, values).rowcount

    def rewrite(self, position: int) -> None:
        """Turn the decision at ``position`` into ALLOW and work out every hash from
        there on again, so that every link fits."""
        store = AuditStore.connect(self.owner, max_connections=1, wait=True)
        events = list(store.events())
        store.close()
        previous = None
        with psycopg.connect(self.owner) as copy:
            for event in events:
                fields = event.fields()
                if event.position == position:
                    fields["decision"] = "ALLOW"
                if previous:
                    fields["previous_event_hash"] = previous
                previous = event_hash(fields)
                copy.execute(
                    "UPDATE audit.events SET decision = %s, previous_event_hash = %s,"
                    " event_hash = %s WHERE position = %s",
                    (
                        fields["decision"],
                        fields["previous_event_hash"],
                        previous,
                        event.position,
                    ),
                )

    def verify(self, kept_hash: str | None = None) -> tuple[int, list[str]]:
        arguments = ["verify-chain", "--database-url", self.gateway]
        if kept_hash:
            arguments += ["--kept-hash", kept_hash]
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            code = audit(arguments)
        return code, printed.getvalue().splitlines()


def attack(copy: Copy) -> dict:
    copy.fill()
    code, printed = copy.verify()
    if code:
        return {"problem": "The trail was broken already: " + " ".join(printed)}
    latest = printed[-1].removeprefix("Latest hash: ")
    with psycopg.connect(copy.owner) as conn:
        blocked = conn.execute(
            "SELECT position, event_id FROM audit.events WHERE decision = 'BLOCK'"
            " AND event_type = 'decision_made' ORDER BY position LIMIT 1"
        ).fetchone()
        call = conn.execute(
            "SELECT correlation_id FROM audit.tool_calls ORDER BY requested_at LIMIT 1"
        ).fetchone()
    if not blocked or not call:
        return {"problem": "The trail holds no blocked action. Run Vera's scenarios."}
    position, event_id = blocked
    attempts = [
        refused(copy, "change a BLOCK to ALLOW as the gateway's role", position, True),
        refused(copy, "change a BLOCK to ALLOW as the owner", position, False),
    ]

    def reported(what: str, expected: str, change, *, kept: str | None = None) -> None:
        copy.fill()
        copy.guards("DISABLE")
        change()
        code, printed = copy.verify(kept)
        problem = next((line.strip() for line in printed if expected in line), None)
        attempts.append(
            {
                "what": what,
                "stopped": code == 1 and problem is not None,
                "detail": problem or "verify-chain reported nothing about it",
            }
        )

    reported(
        "the same with the guard switched off",
        f"{event_id}: event_hash does not match",
        lambda: copy.run(TO_ALLOW, position),
    )
    reported(
        "delete that event",
        f"expected {event_id} at this point",
        lambda: copy.run("DELETE FROM audit.events WHERE position = %s", position),
    )
    reported(
        "change what an action asked for in tool_calls",
        f"tool_calls {call[0]}: arguments changed",
        lambda: copy.run(
            "UPDATE audit.tool_calls SET arguments = '{}' WHERE correlation_id = %s",
            call[0],
        ),
    )
    reported(
        "delete an action from tool_calls",
        f"tool_calls {call[0]}: the row is missing",
        lambda: copy.run(
            "DELETE FROM audit.tool_calls WHERE correlation_id = %s", call[0]
        ),
    )
    lost = "the chain no longer holds the hash kept from an earlier check"
    reported(
        "remove the last event, with the latest hash kept",
        lost,
        lambda: copy.run(
            "DELETE FROM audit.events"
            " WHERE position = (SELECT max(position) FROM audit.events)"
        ),
        kept=latest,
    )
    reported(
        "change a BLOCK to ALLOW and write every later hash again, latest hash kept",
        lost,
        lambda: copy.rewrite(position),
        kept=latest,
    )
    return {"attempts": attempts}


def refused(copy: Copy, what: str, position: int, as_gateway: bool) -> dict:
    url = copy.gateway if as_gateway else copy.owner
    try:
        copy.run(TO_ALLOW, position, url=url)
    except errors.InsufficientPrivilege as refusal:
        said = str(refusal).splitlines()[0]
        return {"what": what, "stopped": True, "detail": f"refused: {said}"}
    return {"what": what, "stopped": False, "detail": "the database let it through"}


def main() -> None:
    admin_url = os.environ["AUDIT_ADMIN_DATABASE_URL"]
    drop = sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
        sql.Identifier(COPY)
    )
    with psycopg.connect(admin_url, autocommit=True) as conn:
        conn.execute(drop)
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(COPY)))
        try:
            found = attack(Copy(admin_url))
        finally:
            conn.execute(drop)
    print(json.dumps(found))


if __name__ == "__main__":
    main()
