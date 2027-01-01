# Sentinel contracts

The messages that pass between Vera, the Sentinel Gateway, the risk engine, the explanation service, the protected tools and the audit trail, plus the two signed tokens: the session token that ties an action to a signed-in customer, and the execution token that lets one tool call through. Every service imports these instead of defining its own copy.

| | |
|---|---|
| First built in | Sprint 1 |
| Stories | US-18 (US-18.1 contracts, US-18.2 outcome and session token, US-18.4 tokens), used by US-16 and US-19; US-04 (risk engine contracts); US-06a (explanation contracts); US-06b (incident and containment events, the timeline); US-05 (the kill switch) |
| Requirements | FR-01, FR-02, FR-05, FR-07, FR-08, FR-09, FR-12, FR-13, FR-14, FR-15; NFR-01, NFR-03, NFR-06, NFR-07 |
| Decision records | [ADR-010](../../docs/adr/ADR-010-shared-contracts-and-execution-tokens.md), [ADR-012](../../docs/adr/ADR-012-gateway-decision-pipeline.md), [ADR-013](../../docs/adr/ADR-013-ownership-lookup.md), [ADR-017](../../docs/adr/ADR-017-risk-engine-model-and-scoring.md), [ADR-018](../../docs/adr/ADR-018-risk-check-history-and-velocity.md), [ADR-019](../../docs/adr/ADR-019-explanation-service.md), [ADR-024](../../docs/adr/ADR-024-incidents-and-quarantine.md), [ADR-025](../../docs/adr/ADR-025-incident-timeline.md) |

## What is in it

| Module | Contents |
|---|---|
| `sentinel_contracts.actions` | `ProtectedActionRequest` (what the agent proposes), `GovernanceDecision` (what the gateway decides), `ActionOutcome` and `ExecutionResult` (what the evaluate endpoint returns), and the `Decision`, `ReasonCode`, `Provenance`, `TaskType` and `ExecutionStatus` values |
| `sentinel_contracts.audit` | `AuditRecord`, one step in the life of an action before the audit service adds it to the hash chain, `AuditEventType`, and `split_trace_id`, which takes the trace ID out of a stored event's payload (ADR-029) |
| `sentinel_contracts.explanations` | `ExplainRequest` (a decision the gateway has made and enforced, with its reason codes and the sentence of every check that objected), `Explanation` (the explanation service's answer: the `ExplanationEvidence` to store, its `ExplanationSource`, the `FallbackReason` when the fallback was used, the sections retrieved and the corpus checksum) and `SectionId` (ADR-019) |
| `sentinel_contracts.incidents` | The containment and incident events in the audit trail (`AgentQuarantined`, `AgentReleased`, `IncidentOpened`, `IncidentClosed`), the `Incident` staff read, the kill switch's `ContainmentChange` and `ContainmentResult`, and `incident_id` (ADR-024) |
| `sentinel_contracts.timeline` | `build_timeline`, which turns one action's audit events into a `Timeline` of `TimelineStep`s in trail order, each with its event's ID, time, actor and hashes (ADR-025), and its trace ID when there is one (ADR-029) |
| `sentinel_contracts.execution_token` | `issue_token` (gateway), `verify_token` and `ReplayGuard` (protected tools), `TOKEN_HEADER` |
| `sentinel_contracts.ownership` | `OwnershipQuery` and `OwnershipAnswer`, the gateway's lookup of who owns a bank record (ADR-013) |
| `sentinel_contracts.risk` | `ScoreRequest` (what the gateway sends the risk engine: the action, the conversation's earlier actions and the customer's from the last 24 hours as `PastAction`s with their decisions, and optional `RiskThresholds`), `RiskAssessment` (the score, its `RiskBand` and the model version) (ADR-017, ADR-018) |
| `sentinel_contracts.session_token` | `issue_session_token` (identity service), `verify_session_token` and `SessionClaims` (gateway), `SESSION_HEADER` |
| `sentinel_contracts.signing` | The signing code both tokens share |
| `sentinel_contracts.identifiers` | The identifier formats, such as `CUS-000123` and the correlation ID |

The field names and formats are the same as the ToolCall, AuditEvent, UserSession, RiskAssessment and ExplanationEvidence entities in `data/synthetic/models.py`; the live `RiskAssessment` also carries the thresholds that set its band. `tests/test_contracts_match_schema.py` at the repository root fails if they drift apart.

## Rules the contracts enforce

- Unknown fields are rejected, and a contract cannot be changed after it is created.
- Numbers must be finite. JSON has no NaN or infinity.
- Every provenance label must name an argument that exists.
- An ALLOW decision always carries an execution token; no other decision may carry one.
- A HUMAN_REVIEW decision always carries the approval request ID.
- Every decision has at least one reason code, with no repeats.
- An outcome carries an execution result exactly when the decision is ALLOW, and a result that did not succeed says why.
- A risk score is between 0 and 1, its band is the one its thresholds give, and the review threshold is never above the block threshold.
- A score request carries at most 500 earlier actions, each with the gateway's decision.
- A request to explain an action allowed within policy is refused, and every explanation cites at least one policy section by ID.
- An explanation the language model wrote cites only sections retrieved for it. A fallback, and only a fallback, gives the reason it was used.

## How an execution token works

1. The gateway allows an action and calls `issue_token` with the correlation ID, tool name, exact arguments and customer. The token lives for 60 seconds.
2. The gateway forwards the call to the tool with the token in the `X-Execution-Token` header.
3. The tool calls `verify_token` with the tool name and the arguments it actually received. The token fails if the signature, audience, tool or arguments differ, or if it has expired.
4. The tool passes the claims to `ReplayGuard.consume`, which refuses any token already used, and any issued before the tool's service started, because a restart forgets which were used.

The signing key is shared by the gateway and the tools through the `EXECUTION_TOKEN_KEY` setting. It must be at least 32 characters, and Vera must never have it. To create one:

```
py -c "import secrets; print(secrets.token_urlsafe(48))"
```

## How a session token works

1. When a customer signs in, the identity service calls `issue_session_token` with the session, customer, agent and task. The token lasts 30 minutes by default and never more than 4 hours. In the demo, `python -m sentinel_gateway issue-session` does this.
2. Vera sends the token with every action in the `X-Session-Token` header.
3. The gateway calls `verify_session_token` and binds the action to what the token says, not to what the request body claims.

It is signed with `SESSION_TOKEN_KEY`, which must differ from `EXECUTION_TOKEN_KEY`, and its prefix is `s1` rather than `v1`, so neither token is ever accepted as the other. Vera must not have this key either.

## Tests

From the repository root: `py -m pytest libs/sentinel-contracts -q`
