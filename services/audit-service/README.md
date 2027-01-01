# Audit and incident service

Stores the hash-linked audit trail in PostgreSQL and checks it. The gateway writes to it for every action; the `verify-chain` and `completeness` commands prove the trail is intact and whole. Incidents and the quarantine of agents are recorded in the same trail (ADR-024), and the `timeline` command tells one action's events in order, as the dashboard does (ADR-025).

| | |
|---|---|
| First built in | Sprint 1, extended in Sprint 3 |
| Stories | US-19 (tasks US-19.1 to US-19.5); US-06b (US-06b.2 the timeline command) |
| Requirements | FR-13, FR-14; NFR-06, NFR-11 |
| Decision records | [ADR-005](../../docs/adr/ADR-005-postgresql-pgvector.md), [ADR-014](../../docs/adr/ADR-014-hash-linked-audit-trail.md), [ADR-022](../../docs/adr/ADR-022-dashboard-approval-screens.md) (the reader role), [ADR-024](../../docs/adr/ADR-024-incidents-and-quarantine.md) (incidents and quarantine), [ADR-025](../../docs/adr/ADR-025-incident-timeline.md) (the timeline), [ADR-028](../../docs/adr/ADR-028-shared-decision-record.md) (the gateway's record of decisions) |

## What is stored

Schema `audit` in the shared PostgreSQL database:

| Table | Holds |
|---|---|
| `audit.events` | Every audit event, in the shape of the AuditEvent entity in `data/synthetic/models.py`, with `previous_event_hash` and `event_hash` |
| `audit.tool_calls` | Every well-formed action Vera proposed, one row per correlation ID (the ToolCall entity) |
| `audit.schema_migrations` | Which migrations have run |

Beside it, in schema `gateway`, migration 005 creates `gateway.decisions`: the gateway's record of decisions by correlation ID, which every gateway replica shares (US-23b.1, ADR-028). It is not part of the audit trail. The gateway claims a correlation ID there for the first copy of a request, stores the outcome once it is decided, gives up a claim whose decision failed, and removes rows after an hour, through `claim_decision`, `decision`, `keep_decision` and `release_decision`.

## Incidents and containment

Four event types record incidents and the containment of agents: `agent_quarantined`, `agent_released`, `incident_opened` and `incident_closed`. Each names the agent in its payload as `agent_id`, and migration 004 indexes them by agent, so an agent's latest quarantine or release is one index lookup.

- `incident_opened` carries the agent, the kind of incident, its severity, a one-line summary and the correlation IDs of the actions it covers. The gateway writes it under the correlation ID of the action that opened it, after that action's final event.
- An incident's ID is `INC-` and the six-digit position of its `incident_opened` event, the same number as that event's `EVT-` ID. Nothing else stores it.
- `incident_closed` carries the incident's ID, the agent and the reason it was closed.
- `agent_quarantined` carries the agent, the cause (`repeated_violations` or `kill_switch`), the reason and, for repeated violations, the blocked actions that led to it. `agent_released` carries the agent and the reason.

The gateway reads an agent's latest quarantine or release with `latest_containment`, the decisions that blocked its recent actions with `blocked_decisions`, to count them towards a quarantine, and the agent's quarantine incidents still open with `open_incidents`, which a release closes (US-05).

Each event's hash follows the audit hash rule in `data/synthetic/README.md`: SHA-256 of every field except `event_hash`, as JSON with sorted keys and no spaces. The first event points at 64 zeros. Writers take a lock for each append, so the chain stays one unbroken line even with several gateway threads or replicas.

The hash covers the values as PostgreSQL returns them. `jsonb` keeps what a number is worth, not how it was written, so `1e16` comes back as `10000000000000000`. The store makes that change before it hashes, so an agent cannot make an honest event look tampered with by its choice of numbers (US-29).

## Append-only

- The gateway connects as `sentinel_gateway`, a role that can insert and read audit rows and nothing else. Updates, deletes, truncation and schema changes are refused with "permission denied". Its only other right is to select, insert, update and delete rows of `gateway.decisions`, outside the audit trail.
- The dashboard connects as `audit_reader`, a role that can only read `audit.events`. It cannot read the other tables, `gateway.decisions` included, or write anything. It can sign in only once `migrate` has given it a password; running `migrate` without `AUDIT_READER_DB_PASSWORD` takes the sign-in away again.
- A trigger refuses updates, deletes and truncation for every role, the table owner included.
- Someone who owns the tables can still switch the trigger off and edit a row. `verify-chain` then reports the exact event that was changed.
- `audit.tool_calls` is not in the chain, but the risk check reads a customer's earlier actions from it. So `verify-chain` also compares each row with the request in its action's `action_received` event, which is in the chain, and reports a row that was changed, deleted or added.
- The chain alone cannot show that its newest events were removed, or that someone changed an event and worked out every later hash again. `verify-chain` prints the latest hash. Keep it outside the database, and give it to a later check with `--kept-hash`: the chain must still hold it.

## Commands

```
python -m sentinel_audit migrate        # create or update the schema and the two roles
python -m sentinel_audit verify-chain   # check every link and tool call; exit code 1 on a problem
python -m sentinel_audit verify-chain --kept-hash <hash>   # also: still holds an earlier check's latest hash
python -m sentinel_audit completeness   # check every action has received, decided and final events
python -m sentinel_audit timeline <correlation-id>   # one action's timeline as JSON, then check the chain
```

| Variable | Used by | Meaning |
|---|---|---|
| `AUDIT_ADMIN_DATABASE_URL` | `migrate` | An account that may create schemas and roles, for example the PostgreSQL superuser, or Render's default user, which is not a superuser (ADR-027) |
| `AUDIT_GATEWAY_DB_PASSWORD` | `migrate` | Password for `sentinel_gateway`, at least 16 characters |
| `AUDIT_READER_DB_PASSWORD` | `migrate` | Password for `audit_reader`, at least 16 characters. Optional: without it the role cannot sign in |
| `AUDIT_DATABASE_URL` | `verify-chain`, `completeness`, `timeline`, and the gateway | Connection as `sentinel_gateway` |

`migrate` is safe to run again. A role that exists only has its password set, and `migrate` stops if the role has a right it must not have, such as SUPERUSER or CREATEDB.

A complete trail has `action_received`, one `decision_made` with its reasons, and the one final event that fits the decision: `action_executed` for ALLOW, `approval_requested` for HUMAN_REVIEW, `action_stopped` for BLOCK and QUARANTINE. A held action is complete while it waits. Once the gateway has settled it (US-03), it also needs one `approval_decided` with its reasons after `approval_requested`, then one `action_executed` for ALLOW or `action_stopped` for BLOCK and QUARANTINE. No other action may have `approval_decided`.

Containment and incident events are left out of these checks. Under an action's correlation ID they must come after its final event. A correlation ID that holds only these, as an administrator's quarantine or release does, is complete.

`completeness` also takes `--correlation-id <id>` (repeatable) for actions that must be present. The same check, `sentinel_audit.completeness.check_completeness`, works on the gateway's in-memory records too, so the scenario evaluation in US-26 can reuse it.

`timeline` prints the action's steps in the order of the trail, from the request to how it ended, each with its event ID, time, actor, correlation ID and hashes. The timeline is built by `sentinel_contracts.build_timeline`, the same function the dashboard uses. The JSON goes to standard output and the chain check to standard error, so `> timeline.json` saves the JSON alone. It exits with 1 if the action has no events or the chain is broken anywhere, and the JSON is still printed in the second case.

## With Docker Compose

`docker compose up` runs `migrate` once before the gateway starts. Afterwards:

```
docker compose run --rm audit verify-chain
docker compose run --rm audit completeness
docker compose run --rm audit timeline <correlation-id>
```

## Tests

From the repository root: `py -m pytest services/audit-service -q`.

The PostgreSQL tests (the store, the role's privileges and the tamper test, and AT-10 in `tests/acceptance`, which replays an incident from PostgreSQL and checks its chain) need a server and an account that can create databases. They are skipped unless `AUDIT_TEST_DATABASE_URL` is set; CI starts PostgreSQL and sets it. To run them on your machine, start a throwaway server and point the tests at it:

```
docker run --rm -d --name audit-test-db -p 127.0.0.1:5433:5432 -e POSTGRES_PASSWORD=postgres pgvector/pgvector:0.8.7-pg17
$env:AUDIT_TEST_DATABASE_URL = "postgresql://postgres:postgres@localhost:5433/postgres"
py -m pytest services/audit-service tests/acceptance -q
docker stop audit-test-db
```
