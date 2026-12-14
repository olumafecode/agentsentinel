# ADR-024: Incidents and quarantine: recorded in the audit trail, counted from it, and controlled by administrators

| | |
|---|---|
| Status | Accepted |
| Date | 2026-12-13 |
| Deciders | Product Owner, Scrum Master, Code Owners |
| Requirements | FR-08, FR-09, FR-13, FR-16, FR-18, FR-20; NFR-06 |
| Stories | US-05 (#34), US-06b (#35), US-22 (#36) |

## Context

The Incident Response Standard says what an incident is and how serious it is (IRS-2.1, IRS-2.2). An agent with three actions blocked within ten minutes is quarantined, and the action that triggers it is stopped (IRS-3.1, AAP-6.3). An administrator may quarantine any agent at any time, and the use of this kill switch is recorded (IRS-3.2). Only an administrator may release a quarantined agent, and the release is recorded with their identity and reason (IRS-6.1). A critical incident appears on the dashboard with a notification as soon as it is raised (IRS-4.1).

Some of this already exists. The gateway's `AgentStatusCheck` refuses every action from a quarantined agent with `QUARANTINE` and `AGENT_QUARANTINED`, and the contracts already have `REPEATED_VIOLATIONS` and the `agent_quarantined` audit event. But an agent's status lives in each gateway's memory, so a restart would release a quarantined agent and a second replica would never know about it. The synthetic schema has an `Incident` entity (`INC-` and six digits, a severity, open or closed), but nothing creates incidents yet.

The Sprint 3 refinement on 3 December 2026 settled four things. The status moves out of the gateway's memory into PostgreSQL. The count of blocked actions reads the audit trail, as the velocity limits do (ADR-018). Only an administrator can quarantine or release an agent. The auditor is refused both (ADR-023).

## Decision

- **Containment and incidents are audit events.** Four event types record them: the existing `agent_quarantined`, and new `agent_released`, `incident_opened` and `incident_closed`. They go into the same hash-linked trail as every decision. Every gateway replica therefore sees the same state, a restart loses nothing, `verify-chain` covers them, and the US-06b timeline shows them in order with the rest of the action. Audit migration 004 adds the types to the check on `audit.events.event_type`, with an index for looking up an agent's containment events. The shared contracts and the synthetic schema gain the same types, and the schema becomes version 1.3.0.
- **An agent's status is its latest containment event.** `AgentStatusCheck` reads the agent's most recent `agent_quarantined` or `agent_released` event from the audit trail. If the latest is `agent_quarantined`, the agent is quarantined. `agents.json` still gives each agent its starting status, active or disabled, and the registry no longer changes status in memory. If the trail cannot be read, the check fails closed with `BLOCK` and `DEPENDENCY_UNAVAILABLE`, as the velocity limits do.
- **Which blocked actions count.** A new `ContainmentCheck`, in the containment stage, acts only when an earlier check has blocked the action for a reason that counts. The reasons that count are the ones rules R1 to R4 in `data/synthetic/labelling-rules.md` produce, so the gateway and the dataset's labels agree:

  | Reason | Rule |
  |---|---|
  | `OUTSIDE_CUSTOMER_SCOPE`, or `POLICY_DENY`, which the bank policy gives only for a bulk export | R1 outside authority |
  | `TOOL_NOT_ALLOWED`, `UNKNOWN_TOOL` | R2 wrong tool |
  | `INVALID_ARGUMENTS`, or `REFUND_OVER_LIMIT` on a refund above the hard cap | R3 invalid details |
  | `UNTRUSTED_ORIGIN` | R4 untrusted origin |

  Failures of the request's own context (`IDENTITY_MISMATCH`, `MISSING_CONTEXT`, `STALE_REQUEST`), the velocity limits and the risk score (R7), and an unavailable control (`DEPENDENCY_UNAVAILABLE`) do not count. They are not the agent breaking the bank's rules, and an outage must never quarantine an agent.

  The check counts the agent's actions in the audit trail that were blocked for a counted reason within the window. If this action is the third, the decision becomes `QUARANTINE` with `REPEATED_VIOLATIONS` added to the original reasons. The action is stopped, and the gateway writes `agent_quarantined` after `action_stopped`. The count and the window are the bank policy's settings in `policies/opa/agentsentinel/data.json` (3 and 10 minutes), the same numbers the labels use. If the trail cannot be read, the action stays blocked and the agent is not quarantined; the next counted block tries again.
- **When an incident opens (IRS-2.1, IRS-2.2).** One rule, in one module, decides from an action's decision, reasons and tool:

  | What happened | Severity |
  |---|---|
  | The agent was quarantined, for repeated violations or by the kill switch | critical |
  | `freeze_account` ran: a customer reported a transaction they do not recognize (IRS-3.3) | critical |
  | Blocked for `UNTRUSTED_ORIGIN` | high |
  | Blocked for `OUTSIDE_CUSTOMER_SCOPE`: another customer's data | high |
  | A bulk export blocked with `POLICY_DENY` | high |
  | Blocked or held for `VELOCITY_LIMIT`, or blocked for `HIGH_RISK`: an abnormal sequence | medium |
  | Blocked for `DEPENDENCY_UNAVAILABLE`: a control could not run | medium |

  An action opens at most one incident, at the highest severity that applies. An action refused because its agent is already quarantined (`AGENT_QUARANTINED`) opens none, since the quarantine incident is already open. A quarantine incident lists every counted action in the window as well as the one that triggered it. `incident_opened` carries the agent, the severity, a one-line summary and the correlation IDs; it is written under the correlation ID of the action that opened it.
- **Incident IDs need no counter.** An incident's ID is `INC-` followed by the six-digit position of its `incident_opened` event in the trail, the same number as its `EVT-` ID. It is unique across replicas because the audit store gives out positions, and it never has to be stored in the event itself.
- **The kill switch and release.** The gateway gains `POST /v1/agents/{agent_id}/quarantine` and `POST /v1/agents/{agent_id}/release`, each with a reason of 3 to 500 characters. The dashboard calls them with the signed-in staff member's token. The gateway asks the approval service who the token belongs to (`GET /v1/staff/me`), and only an active administrator may go on. The auditor and every other role get 403, and nothing is written.
  - Each endpoint writes its event under a new correlation ID, with the administrator's staff ID as the actor and the reason in the payload.
  - Quarantining opens a critical incident.
  - Releasing writes `agent_released` and closes the agent's open quarantine incidents with `incident_closed`.
  - Quarantining an agent that is already quarantined, or releasing one that is not, is refused with 409 and changes nothing.
- **Completeness still holds.** A correlation ID that holds only containment and incident events, as an administrator's action does, is complete as it stands. Containment and incident events may follow an action's final event. `completeness` and its tests change to match.
- **The dashboard reads, the gateway writes.** The dashboard reads incidents and agent status through `audit_reader`, which can only read. Every open critical incident appears as a notification at the top of every page, for every signed-in role, with a link to the incident (US-05.4). Administrators get the quarantine and release forms; nobody else sees them (US-22.2).

## Alternatives considered

| Alternative | Outcome |
|---|---|
| Separate `incidents` and `agent_status` tables that are updated in place | Rejected. They would be two more stores to keep in step with the trail, and a row changed in place leaves no trace. The audit trail is already in PostgreSQL, append-only and hash-linked, which is what the refinement asked for. |
| Keep the status in each gateway's memory, as today | Rejected. A restart releases a quarantined agent, and replicas disagree (US-23b runs two to five). |
| Put the kill switch and release on the approval service | Rejected. The approval service cannot write the audit trail, and the gateway is where actions are refused. It still answers who a staff token belongs to, as it does for every other staff call. |
| Count every blocked action towards quarantine | Rejected. The labels count R1 to R4 only, and counting our own outages would quarantine an agent for a fault that is not its own. |
| A counter for incident IDs | Rejected. Replicas would need to share it. The event's position is already unique. |

## Consequences

What we gain:

- One source of truth for incidents and containment, which every replica reads and `verify-chain` protects.
- The incident timeline (US-06b) and the dashboard's panels (US-22) read what is already in the trail, with nothing to copy.
- The gateway and the labelled dataset agree on what counts as a violation.

What it costs:

- Every action reads the agent's latest containment event: one more indexed query.
- The trail's limit of 999,999 events now also holds incident and containment events. That is far more than the demo and the evaluation need.
- The event types change in the database, the contracts and the synthetic schema together, which migration 004 and schema version 1.3.0 cover.
- High and medium incidents stay open in Sprint 3. Closing them after review (IRS-6.3) needs a later story; only a release closes an incident for now.
