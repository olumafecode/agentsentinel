# ADR-028: The gateway's record of decisions in PostgreSQL, shared by every replica

| | |
|---|---|
| Status | Accepted |
| Date | 2026-12-21 |
| Deciders | Product Owner, Scrum Master, Code Owners |
| Requirements | NFR-03, NFR-04, NFR-05 |
| Stories | US-23b (#223), US-18 |

## Context

ADR-012 makes decisions idempotent: the gateway keeps each outcome under its correlation ID, with a fingerprint of the caller, the session token and the exact body. A repeat gets the stored outcome and nothing runs again; a different request with the same ID gets HTTP 409. That record is in each gateway's memory, so ADR-012 and ADR-026 keep the gateway to one copy until the record moves to PostgreSQL.

US-23b runs the gateway as 2 to 5 replicas. Its first criterion is: "Given two gateway replicas, when the same correlation ID reaches both, then one decision is made and the action runs once." Vera resends a request that timed out, and the second copy can reach the other replica while the first is still being decided. With a record in each process, both replicas would decide it, and a refund would be paid twice.

Every other piece of state the gateway reads is already in PostgreSQL: the audit trail, the history the risk check reads (ADR-018), quarantine (ADR-024), and the lock that stops two gateways settling the same held action (ADR-021).

## Decision

**Where.** The record is a table, `gateway.decisions`, in the audit database, which every replica already uses. It is in its own schema, `gateway`, and is not part of the audit trail: the gateway changes and deletes its rows, and the `audit` schema stays append-only. Migration 005 of the audit service creates it, so it arrives wherever the audit schema does: Compose, Kubernetes and the Deploy workflow's database step. The gateway's role, `sentinel_gateway`, may select, insert, update and delete its rows, and nothing else there. The dashboard's `audit_reader` cannot read it.

**What a row holds.** The correlation ID, the request's fingerprint (a SHA-256 hash, as in ADR-012), a claim (a random UUID for the request that made it), when it was claimed, and, once decided, the outcome as JSON and when it was stored.

**How a request is decided once.**

1. **Claim.** In one transaction, the gateway inserts a row for the correlation ID, or finds the row already there. Of two requests that arrive together, at one replica or two, exactly one inserts it.
2. **The request that made the claim** is decided and, if allowed, run, exactly as before. Its outcome is then stored in the row.
3. **An identical request that finds the claim** waits for the outcome, reading the row every 0.1 seconds, and answers with it, marked `X-Idempotent-Replay: true`. It waits at most 12 seconds: longer than a decision takes with the default timeouts, and shorter than the 15 seconds Vera waits. Past that it gets HTTP 503 `decision_in_progress` and nothing runs; Vera sends it again and finds the outcome.
4. **A different request that finds the claim** gets HTTP 409 `correlation_id_conflict`, as before.

**When something fails.**

- If deciding fails, for example because the audit trail cannot be written, the claim is given up, so the request can be tried again, as before.
- If the record cannot be read or written, the request gets HTTP 503 `decision_record_unavailable` before anything is decided. The gateway's readiness check reports the record as `decisions`, and the gateway is not ready while the record cannot be used.
- If the outcome cannot be stored after the action ran, the caller still gets it, and the claim stays without an outcome. So does the claim of a gateway that stops part way through a decision. Every repeat is then refused with HTTP 503 until the claim is an hour old. The action may have run, and running it twice is what the record exists to prevent. By then the request is far older than the 5 minutes the freshness check allows, so it cannot be run again anyway.

**How long.** A row holds its correlation ID for an hour, as in ADR-012. A claim older than that no longer holds it, and each claim removes up to 100 such rows, skipping any another replica is working on, so two replicas never wait for each other to clean up.

**Without PostgreSQL.** When the audit sink is not the PostgreSQL store (local runs and most unit tests), the record stays in memory, as in ADR-012, which suits one process.

**Kubernetes.** With the record shared, the gateway runs two copies with Kubernetes' default rolling update in place of one copy with `Recreate` (ADR-026). One keeps answering while the other is replaced. US-23b.2 adds the autoscaler that runs 2 to 5.

## Alternatives considered

| Alternative | Outcome |
|---|---|
| Read the outcome back from the audit trail, which already has every decision by correlation ID | Rejected. Two replicas could both find nothing and both decide, so a lock is needed anyway, and rebuilding the exact answer from several events would be fragile. The trail also keeps no fingerprint, so a different request reusing the ID could not be told apart. |
| Hold a PostgreSQL advisory lock on the correlation ID for the whole decision | Rejected. Each request would hold a database connection while it waits for OPA, the risk engine and the bank, and the same pool is used to write the audit trail, so a burst of requests could leave none free to finish. A row claim holds no connection while the decision runs. |
| Make the load balancer send every request with the same correlation ID to the same replica | Rejected. Neither Kubernetes Services nor Render route by a value in the request body, and a replica that restarts would still forget its record. |
| Redis or another shared cache | Rejected. One more service to run and secure, when PostgreSQL is already there. |
| Keep the table in the `audit` schema | Rejected. The gateway must update and delete these rows, and the audit schema's rule is that nothing there changes (ADR-014). |

## Consequences

What we gain:

- A request that reaches two gateway replicas is decided once and run once, which is US-23b's first criterion, so the gateway can scale out.
- A gateway restart no longer forgets the outcomes of the last hour (ADR-012's known gap).
- The gateway can be replaced without a gap in Kubernetes.

What it costs:

- Every action with a correlation ID makes three more short database calls: the claim, the stored outcome, and a cleanup that usually removes nothing.
- A repeat that arrives while the first copy is still being decided holds a request thread for up to 12 seconds, though no database connection.
- The stored outcome holds what the gateway answered: for an allowed action, the bank's result and the execution token. The token has already been used and expires within 60 seconds (ADR-010), and only the gateway's role can read the table. Rows are removed after an hour.
- A claim left without an outcome blocks its correlation ID for an hour, which is safe but means a request that could not be stored cannot be repeated.
