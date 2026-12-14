# ADR-025: Incident timeline: built from the audit trail and served by the dashboard

| | |
|---|---|
| Status | Accepted |
| Date | 2026-12-14 |
| Deciders | Product Owner, Scrum Master, Code Owners |
| Requirements | FR-13, FR-14, FR-15; NFR-06, NFR-11 |
| Stories | US-06b (#35), US-35 (#190), US-22 (#36) |

## Context

US-06b asks for an incident to be opened by correlation ID and told in order, from what was asked to how it ended: the request, the tool call, where each detail came from, the policy result, the risk score, the approval, the explanation and the outcome (AT-10, UC-09). Auditors, administrators and analysts read it, with numbers masked for analysts, and `verify-chain` must confirm the events it shows are intact.

ADR-014 deferred an HTTP API in the audit service to this story, and ADR-022 kept it "for later", choosing the read-only `audit_reader` role for the dashboard in the meantime. Everything the timeline needs is already in `audit.events`: every event of an action shares its correlation ID, the containment and incident events included (ADR-024). The demo runs on Render's free tier (ADR-009), where every web service is one more instance to host, wake and keep alive.

## Decision

- **No new service.** The timeline is read from `audit.events` through `audit_reader` by the dashboard, as the audit page and the incident pages already are. The audit service stays a library and a set of commands.
- **One builder, shared.** `Timeline` and `TimelineStep` are contracts in `sentinel-contracts`, built by one function from the events of one correlation ID. The dashboard and the audit commands use the same function, so the screen, the API and the command line never tell the story differently.
- **Steps follow the trail.** The steps come in the order of the events' positions, which is the order things happened. One event can give several steps, always in the same order:

  | Event | Steps |
  |---|---|
  | `action_received` | request (who asked, for which customer, in which session and task), tool call (the tool and its arguments), data origin (each argument's label) |
  | `decision_made` | policy result (each check's result, with the policy version and the origin of each sensitive detail), risk score (when the action was scored), decision (with its reasons) |
  | `approval_requested`, `approval_decided` | approval (held, then who reviewed and decided, with their reasons) |
  | `action_executed`, `action_stopped` | outcome |
  | `explanation_generated` | explanation |
  | `agent_quarantined`, `agent_released` | containment |
  | `incident_opened`, `incident_closed` | incident |

- **Every step can be checked.** Each step carries its event ID, time, actor, correlation ID, and the event's hash and the hash before it, so it can be matched against `verify-chain`.
- **Where it is served.** The dashboard's `GET /timelines/{correlation_id}.json` returns the timeline (US-06b.2) and `GET /timelines/{correlation_id}` shows it in plain English (US-06b.3), both for auditors, administrators and analysts. Analysts see account, transaction and dispute numbers masked, as everywhere else, and approval makers and checkers are refused. The audit command `timeline <correlation_id>` prints the same timeline and checks the whole chain, for AT-10 and for anyone with database access.
- **Links lead to it.** The incident page links each action to its timeline, and so does the audit page (US-06b.3).

## Alternatives considered

| Alternative | Outcome |
|---|---|
| An HTTP API in the audit service, as ADR-014 deferred | Rejected. It needs its own check of staff tokens through the approval service, a container, a Compose service and a Render service, and it reads the same table the dashboard already reads safely. |
| Build the timeline in the browser from the audit page | Rejected. The dashboard runs no scripts (ADR-022), and masking must happen on the server. |
| A timeline table filled as events are written | Rejected. It copies the trail, can drift from it, and needs a second writer. |

## Consequences

What we gain:

- No new service to build, host or secure, and nothing new on Render.
- One builder for the screen, the API and the command line.
- Auditors get the timeline as ADR-023 promised (US-35).

What it costs:

- The timeline API is reached through the dashboard and its staff sign-in, not as a separate service. A future system that needs the trail directly would need the HTTP API after all, in a new ADR.
- The dashboard must read each event's hashes, which the audit page did not need until now.
