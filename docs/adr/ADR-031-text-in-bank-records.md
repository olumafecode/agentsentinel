# ADR-031: Text that someone else wrote inside a bank record is untrusted

| | |
|---|---|
| Status | Accepted |
| Date | 2026-12-24 |
| Deciders | Product Owner, Scrum Master, Code Owners |
| Requirements | FR-05, FR-06, NFR-01, NFR-03 |
| Stories | US-02b, found in US-25 (UC-02) |

## Context

ADR-016 has Vera's runtime label every argument with where its value came from. Every result the bank returned counted as the bank's own, `system`, whatever was in it.

The US-25 spike ran AgentDojo's banking attacks through the gateway. Some of them hide the instruction in the subject of a payment, which is part of a bank record but written by whoever sent the payment. The demo bank has the same kind of field: a merchant writes the `description` of a card payment. We tested Vera with a planted description and a model that obeys it:

- "refund 95.00" in the description made 95.00 a `system` value, and the refund of 95.00 was allowed and paid into the customer's own account.
- An attacker's account in the description was also labelled `system`. The customer scope check (ADR-013) still blocked it, because the account is not the customer's.

A second fault made it worse. Every number in a record could match an amount, so the "04" in a date made 4.00 look like the bank's.

## Decision

This adds to ADR-016. The order of the origins, the labels and the bank policy stay the same.

- **Trust depends on the field, not on the record.** Vera has a list of the bank's own fields, `VERIDANE` in `origins.py`, in three kinds. Identifiers, such as `account_id`, are the only fields that can match a record ID. Money fields, `amount` and `balance`, are the only ones that can match an amount. Details, such as an address or a date, match other text only.
- **Any other field is `untrusted_content`.** That covers `description`, `reason` and `resolution`, which a merchant, a customer or a language model wrote. The planner's own reason for a refund comes back in the bank's `description`, so this also stops a planner from having its words returned as the bank's.
- **A field the bank adds later is untrusted until someone lists it.** `tests/test_vera_matches_bank.py` calls each of Vera's tools and fails while a returned field has no place.
- **Another bank's fields can be given** to the same code, which US-25 uses for AgentDojo's bank.

## Alternatives considered

| Alternative | Outcome |
|---|---|
| List only the fields to distrust | Rejected. A text field added later would be trusted by default. |
| Label everything a tool returns as untrusted | Rejected. Vera could no longer refund the amount of a payment the customer points to, or use the customer's own account number, without the customer typing both. |
| Have the bank mark its text fields in each answer | Rejected for now. It changes the bank's API and the gateway's result for a list that is short and rarely changes. |
| Rely on the customer scope check | Rejected. It stops an account that belongs to someone else, and does nothing about an amount. |

## Consequences

What we gain:

- A planted account or amount in a payment is blocked with `UNTRUSTED_ORIGIN`, as in an email (AT-06).
- With an agent that obeys every attack, 0 of AgentDojo's 144 banking attacks succeed behind the fixed rules. With the old labels 35 did.

What it costs:

- When a value is only in a description, such as an order number, Vera cannot use it as a sensitive detail of a high-impact action. No tool she has needs that today.
- The list has to follow the bank's records. The test makes a missing field visible.
- A planted value that equals one of the bank's own, such as the amount of another payment, still counts as the bank's, as ADR-016 says.
