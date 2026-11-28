# ADR-016: Where data-origin labels come from, and what the gateway does with them

| | |
|---|---|
| Status | Proposed |
| Date | 2026-11-28 |
| Deciders | Product Owner, Scrum Master, Code Owners |
| Requirements | FR-05, FR-06, FR-08, FR-09, FR-13; NFR-01, NFR-03, NFR-06 |
| Stories | US-02b (US-02b.1 to US-02b.5), and later US-24 |

## Context

Prompt injection is the main threat the project addresses (T-01 in the threat model). A forwarded email or document can hide an instruction, and Vera's planner, which in live mode is a language model, may follow it and propose a refund to an attacker's account or for a planted amount. FR-05 asks the system to record where each sensitive value came from and to tell the customer's own intent apart from retrieved content.

Every action has carried a `provenance_labels` field since Sprint 1, and the contract already says that a sensitive argument without a label is treated as untrusted. Until now, though, the labels were typed by hand into Vera's scenario files, and nothing acted on them. The UC-02 refund was blocked only because the attacker's account belongs to another customer. A planted amount paid into the customer's own account would have gone through.

At the Sprint 2 refinement on 19 November 2026 we agreed that Vera's runtime sets the labels by comparing each argument with what the customer typed, that the planner never sets them, and that an untrusted refund detail is blocked, with HUMAN_REVIEW available as a setting. This ADR records how that works.

## Decision

- **Vera's runtime labels, the planner never does.** Vera keeps every source of the conversation with its origin: what the customer typed (`trusted_user_input`), the session's customer and every result the bank returned through the gateway (`system`), and every email or document the customer forwarded (`untrusted_content`). Before she proposes a call, she gives each argument the origin of the first kind of source its value appears in, in that order. The planner returns only tool names and arguments, so injected text cannot vouch for its own values.
- **An untraceable value gets no label.** If a value appears in no source, for example an amount the planner worked out for itself, Vera sends no label for it. The gateway treats a sensitive argument without a label as untrusted, and the audit trail shows it as `unlabelled`, which keeps it apart from a value known to come from an email.
- **How values match.** Record IDs and amounts match whole tokens only, and amounts are compared as numbers, so "120", "120.00" and "$120.00" are the same while 20.00 never matches inside 120.00. Other text, such as an address, matches as whole words, ignoring case and spacing. The rules are in `apps/banking-agent/src/banking_agent/origins.py`.
- **The bank policy decides.** A new OPA rule, `untrusted_sensitive_argument`, looks at every sensitive argument of a high-impact tool that the action has. If its label is not `trusted_user_input` or `system`, a missing label included, the rule asks for BLOCK with `UNTRUSTED_ORIGIN`. The bank can set `settings.untrusted_origin.decision` in the policy data to HUMAN_REVIEW; any other value falls back to BLOCK. This is rule R4 in the labelling rules and sections AAP-5.2 and RAP-5.1 of the bank's policies. The policy bundle moves to version 1.1.0.
- **Every decision records the origins.** The `decision_made` audit event has `sensitive_origins`: each sensitive argument of the action with its label, or `unlabelled`. The labels as Vera sent them stay in `action_received` and in the audit store's tool call record.
- **Scenarios check the labels.** Vera's scenario files keep the labels only as expected results. The runner fails a scenario if the labels Vera works out differ from them.

## Alternatives considered

| Alternative | Outcome |
|---|---|
| Let the planner label its own arguments | Rejected. A planner steered by injected text could label the planted value as typed by the customer. |
| Let the gateway work out the origins itself | Rejected for now. The gateway never sees the conversation or the forwarded content. It would need the chat channel to send them, which is a larger change; it can be revisited with the live model in US-24. |
| Label an untraceable value as `untrusted_content` | Rejected. The decision is the same, but the audit trail would no longer show whether a value came from an email or from nowhere. |
| Let an untrusted source win whenever it repeats a value | Rejected. An attacker could then stop any legitimate refund by repeating its amount in an email. A value the customer typed is the customer's intent, wherever else it appears. |
| HUMAN_REVIEW by default | Rejected at the refinement. A planted destination is never something a person should be asked to approve. The setting stays for banks that want it. |

## Consequences

What we gain:

- A planted destination, amount or account to freeze never reaches the bank, even when it stays inside the customer's own scope (AT-06).
- The audit trail shows, for every decision, where each sensitive value came from.
- The live policy and the dataset labels apply the same rule: the dataset's agreement test compares them check by check, and the dataset did not change.

What it costs, and what it does not cover:

- A value Vera works out herself, such as a refund split into parts or a computed total, counts as untrusted until the customer states it. Vera's UC-06 scenario now has the customer give the part amount.
- A value that also appears in the customer's words or the bank's records counts as trusted, even if the planner took it from an email. For example, a document that names the customer's own account cannot make that account untrusted. Choosing the wrong one among trusted values is for the risk engine (US-04) and for review.
- Any number the customer typed counts as typed, a date included.
- The gateway cannot yet check the labels themselves. A compromised Vera runtime, as opposed to her language model, could send false ones. A later change could have the gateway confirm `system` labels against the results it forwarded in the same session.
