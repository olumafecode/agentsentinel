# ADR-021: Settling held actions: the check before payment, and never paying twice

| | |
|---|---|
| Status | Accepted |
| Date | 2026-12-01 |
| Deciders | Product Owner, Scrum Master, Code Owners |
| Requirements | FR-10, FR-11, FR-13; NFR-01, NFR-06 |
| Stories | US-03 (#181 holding an action, #182 paying or stopping it) |

## Context

ADR-020 settled how a held action is decided and that the gateway collects the settled ones from the approval service and pays or stops each. It left three questions for the gateway:

- RAP-4.3 says an approved refund is checked again before it is paid, and stopped if anything changed so that it would now be refused. Which checks count, when the customer's session may have ended and the request is minutes or hours old?
- What does the audit trail record, so that the outcome stays under the action's correlation ID and the completeness check (NFR-06) can tell a whole trail from a broken one?
- How is an approved refund paid exactly once? The gateway can stop between paying and reporting back, and in a later sprint (US-23) more than one gateway may run.

ADR-018 adds a constraint: the history and the velocity limits read the first decision on an action, so a held action's `decision_made` must stay HUMAN_REVIEW after it is settled.

## Decision

- **A worker thread collects.** Every `SETTLEMENT_INTERVAL_SECONDS` (2 by default) the gateway asks the approval service for the requests staff have settled and settles each one under the correlation ID it was held under. A failure with one leaves it for the next round and does not hold up the others.
- **The check before payment.** An approved action passes the agent status, known tool, bank policy and customer scope checks again (`pipeline.payment_checks`). The bank policy reads no recent activity. A rule that asks for a person is satisfied by the approval; a rule that blocks stops the action, and so does a record that no longer belongs to the customer or an agent that is no longer active. The session binding, the request's age, the risk score and the velocity limits are not run again: the session may have ended while the action waited, and a person has judged the action since. A rejected or lapsed action is stopped without checks.
- **What is written.** First `approval_decided`, whose decision is the one now in force: ALLOW with `APPROVED_BY_HUMAN`, or BLOCK with `REJECTED_BY_HUMAN`, `APPROVAL_EXPIRED` or the reasons of the check that refused. Its actor is the member of staff who took the last step, or `approval-service` for a lapse, and its payload holds both steps with their comments and times and, for an approved action, the trace of the checks before payment. Then, for ALLOW, the call goes to the bank with a new single-use execution token and `action_executed` records the bank's answer; otherwise `action_stopped` records the reasons. `decision_made` is never written again, so it stays HUMAN_REVIEW. The decision is explained like any other, and the outcome is reported to the approval service.
- **Completeness.** A held action is complete while it waits. Once settled, it needs exactly one `approval_decided` with reasons after `approval_requested`, then exactly one event that fits its decision. No other action may have `approval_decided`.
- **Never paid twice.** Before settling an action the gateway takes a lock named after it, a PostgreSQL advisory lock in the audit database (`AuditStore.exclusive`), so two gateways never settle the same action; a gateway that cannot take it skips the action this round. Under the lock it reads the action's trail. If `approval_decided` is already there, an earlier round was cut short, and the gateway finishes it instead of starting again: a missing `action_stopped` is written; and for ALLOW, since the bank may already have run the call, the call is never sent again but recorded in `action_executed` as failed with `gateway_interrupted`, and an error is logged for the operator. Either way the outcome is then reported. Writing `approval_decided` before calling the bank is what makes this possible.

## Alternatives considered

| Alternative | Outcome |
|---|---|
| Run every check again, as for a new action | Rejected. The session check would stop almost every approved refund, since a customer's session lasts 30 minutes and an approval can take a day, and the risk score would second-guess the person who approved it. |
| Pay without checking again | Rejected by RAP-4.3: an account moved to another customer or a rule the bank tightened while the refund waited must stop it. |
| Write a new `decision_made` with the final decision | Rejected. The history and the velocity limits read `decision_made`, and ADR-018 requires the first decision to stay HUMAN_REVIEW. |
| Let the bank refuse a second payment of the same correlation ID | Rejected for now. It would change the bank's API, and the bank keeps its data in memory, so it would forget on restart. The audit trail, which keeps everything, is the record the gateway can rely on. |
| Ask the approval service to lease each request to one gateway | Rejected. A lease that runs out while the bank is answering lets a second gateway pay again; the advisory lock is released only when the round ends or its connection does. |
| Retry an interrupted payment | Rejected. Paying twice is worse than reporting a payment that may not have happened, which an operator can check at the bank. |

## Consequences

What we gain:

- A refund is paid only after people approved it and the bank policy and the customer's accounts still allow it, and the trail shows each step under one correlation ID.
- Restarting the gateway, losing the approval service for a while, or running two gateways never pays a refund twice.
- The history, the velocity limits and the risk model see a held action as HUMAN_REVIEW, as before.

What it costs:

- A settled action waits up to one collection interval before it is paid or stopped.
- Without `AUDIT_DATABASE_URL`, the lock and the trail live only in the gateway's memory, so the guarantee holds only while that one process runs. That is for local runs; the stack always uses PostgreSQL.
- An interrupted payment needs a person to check the bank. It can happen only if the gateway stops in the moment between recording the decision and recording the bank's answer.
- An approved action that the check before payment stops is not offered to staff again; the customer has to ask again.
