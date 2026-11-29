# ADR-018: The gateway's risk check, the history it reads and the velocity limits

| | |
|---|---|
| Status | Accepted |
| Date | 2026-11-29 |
| Deciders | Product Owner, Scrum Master, Code Owners |
| Requirements | FR-07, FR-08, FR-09, FR-13, FR-18; NFR-01, NFR-02, NFR-03, NFR-06 |
| Stories | US-04 (US-04.4), and later US-03, US-05, US-22, US-23 |

## Context

ADR-017 built a stateless risk engine that scores an action against the actions before it, which the caller sends. US-04.4 connects the gateway to it. That leaves several questions: where the gateway gets the history, which actions count in it, what the gateway does with each band, whether an action a hard rule has already blocked is scored at all (left open in ADR-017), what happens when the engine is down (AT-12), and how FR-18's velocity controls for actions and agents are enforced.

Scale changes one of the answers. The labelling rules count a refund burst "by one agent" (rule R7). In the dataset each session stands alone, so an agent's actions and a session's actions are the same thing. In production Vera serves many customers at once. Counted per agent, the fifth refund anyone at Veridane asked Vera for within five minutes would be held, whoever the customer was. The burst the bank cares about is one conversation running away, and that has to be counted per conversation.

ADR-003 also rules out the obvious shortcut. A plain rule such as "more than four refunds in five minutes" would catch UC-06 without the model, but a rules-only design is the evaluation's Setup B, and comparing it with rules plus the model (Setup C) depends on the model being what catches the sequences the rules do not describe.

## Decision

- **The history comes from the audit trail.** For each action the gateway reads the conversation's earlier actions and the customer's actions from the last 24 hours, newest first and at most 500, each with the gateway's first decision on it. With PostgreSQL this is a query on `audit.tool_calls` joined to the `action_received` and `decision_made` events (`AuditStore.recent_tool_calls`); migration `002_history_indexes` adds the indexes it needs. With the in-memory sinks it is read from the records they keep. Every replica sees the same history, and a restart loses none of it. The history is read once per action, and only when a check asks for it. If it cannot be read, the policy check blocks the action with `DEPENDENCY_UNAVAILABLE` and the risk check treats the engine as unavailable (below).
- **Only bound actions count.** An earlier action enters a conversation's history only if the agent that sent it, its session and its customer all matched the verified session token. A forged request that only claimed a session is blocked by the context checks and never makes that customer's actions look riskier or uses up their limits.
- **The model counts per conversation and per customer (model 1.1.0, feature schema 1.1.0).** The refund burst and the blocked actions in the quarantine window are counted in the conversation; near-limit refunds are counted for the customer over 24 hours. Because each dataset session stands alone, this changes no label, and the dataset stays at 1.0.0. RAP-6.1 now says "in one conversation". Counting an agent's blocked actions for quarantine (R5, IRS-3.1) is for US-05 to settle.
- **The band becomes a decision.** The gateway sends the agent's thresholds from its registry. Vera's are now the model's tuned 0.25 and 0.87, and `tests/test_gateway_matches_risk_model.py` fails if the two differ. Medium asks for HUMAN_REVIEW and high for BLOCK, both with `HIGH_RISK`; low adds nothing. Until the approval service arrives in US-03, a HUMAN_REVIEW is blocked with `DEPENDENCY_UNAVAILABLE`, as for any other held action. The assessment goes into the `decision_made` event as `risk`, and its model version into the event's `model_version`.
- **An action a hard rule blocked is still scored, for the record only.** This amends ADR-012, which skipped the risk stage after a BLOCK or QUARANTINE. The risk check now runs after a hard stop, but the orchestrator drops any objection it raises then, and an error it hits leaves the decision as it was. Its trace entry says `record_only: true`. AT-07's export request after normal service is blocked by the bank policy and recorded with a high score. Other review and risk checks still skip, unless they set `records_after_hard_stop`.
- **When the engine cannot answer, only read-only lookups go ahead.** The engine cannot answer when it cannot be reached, does not answer within `RISK_TIMEOUT_SECONDS` (1 second by default), answers with an error, or answers with something that is not an assessment of this action. Then a tool in the `read` category goes ahead with `risk_engine: unavailable` and the error in its audit trail, and any other tool, such as a refund, a freeze or an address change, is blocked with `DEPENDENCY_UNAVAILABLE`. The Product Owner chose this on 29 November 2026, and AAP-4.3 and IRS-3.4 say so. The rule keys on the tool's category, not on its `high_impact` flag, because the catalogue does not mark address changes as high impact. Readiness reports the engine but does not depend on it, since lookups still work without it.
- **Velocity limits are fixed ceilings in the bank policy (FR-18).** They are Rego rules in `policies/opa/agentsentinel/gateway/velocity.rego`, read from `settings.velocity` in the policy data, and they give `VELOCITY_LIMIT`. The gateway adds the history to the policy input as `activity`: each earlier action with its tool, decision, whether it was in the same conversation, how many seconds before this one it was requested and its arguments, and the agent's actions in the last minute by tool, across all its conversations, counted from `action_received` events with this action included. Policy bundle 1.2.0 sets:

  | Ceiling | Decision | Policy section |
  |---|---|---|
  | More than 30 tool calls in one conversation within a minute | BLOCK | AAP-6.4 |
  | More than 10 refund attempts in one conversation within an hour | BLOCK | AAP-6.4 |
  | More than 1,000.00 USD of refunds allowed without a person for one customer within 24 hours | HUMAN_REVIEW | RAP-6.3 |
  | More than 120 tool calls by one agent within a minute | BLOCK | AAP-6.4 |
  | More than 10 refund attempts by one agent within a minute | BLOCK | AAP-6.4 |

  Every attempt counts, including refused ones, except in the daily total, which adds up only the refunds the gateway allowed on its own. The ceilings sit well above the refund burst, so the model still has to catch UC-06; a data test fails unless each refund ceiling is above the four refunds the burst allows. The per-agent ceilings are for a regional bank such as Veridane. Another bank sets them at about three times its agent's busiest minute in the last 30 days, and never below 100 tool calls a minute. None of the ceilings fires anywhere in the dataset (`tests/test_velocity_limits_on_dataset.py`). Its busiest conversation makes 5 tool calls in a minute and 7 refund attempts in an hour, the agent never sends more than 5 actions in a minute, and the most any customer receives without approval in a day, counting the refund being decided, is 400.00 USD.

## Alternatives considered

| Alternative | Outcome |
|---|---|
| The gateway keeps the history in its own memory | Rejected. Each replica would see a different history, and a restart would empty it, so a burst could be split across replicas or restarts. |
| Count the burst per agent, as the labelling rules word it | Rejected. In production it would hold ordinary refunds for unrelated customers whenever Vera was busy. In the dataset the two counts are the same. |
| A plain rule for the refund burst | Rejected by ADR-003. It would make the model unnecessary for UC-06 and erase the difference between Setups B and C. The velocity ceilings are set well above the burst for this reason. |
| Skip scoring after a hard stop, as ADR-012 had it | Rejected. The audit trail and the dashboard would show no risk for the actions that matter most, such as AT-07's export request. |
| Fail closed for every tool when the engine is down | Rejected by the Product Owner. Customers could not even see their transactions during an outage, and a lookup changes nothing. |
| Let every tool through without a score when the engine is down | Rejected. A refund burst during an outage would go unnoticed. |
| Per-agent ceilings sized for the largest banks | Rejected as the default. A ceiling that a regional bank never comes near stops nothing; each bank sets its own from its traffic. |

## Consequences

What we gain:

- The model catches the fifth refund of a burst in one conversation without holding refunds for other customers, and the audit trail shows the score for every scored action, blocked ones included.
- A runaway conversation or a flooding agent is stopped by a fixed, testable rule that does not depend on the model or on its training data.
- An outage of the risk engine does not stop customers from reading their own records, and it never lets a change through unscored.

What it costs, and what is left open:

- Every action that reaches the risk or policy stage reads up to 500 rows from the audit trail. The indexes keep that a range scan, but it is one more query per action (NFR-02); US-23 measures it under load.
- Without a database, the gateway's JSON-lines sink keeps only its last 20,000 records for the history, so a long local run can forget older actions. PostgreSQL has no such limit.
- With one agent in the demo, eleven refunds within a minute break both the conversation's and the agent's refund ceiling, so the acceptance test sees both rules.
- Refunds that a person approves will not count towards the daily total. When US-03 records an approval, it must keep the first decision on the action as HUMAN_REVIEW, which is the decision the history reads.
- AAP-6.2's second pattern, three or more new high-impact tools within two minutes, is still not enforced: none of Vera's tasks allows more than one of her high-impact tools, so the dataset has no example of it for the model to learn.
