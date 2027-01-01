# Sentinel Gateway

The Policy Enforcement Point. Every protected action Vera proposes comes here first and gets one decision: ALLOW, HUMAN_REVIEW, BLOCK or QUARANTINE. Only an allowed action reaches the bank, and the gateway forwards it itself with a single-use execution token.

| | |
|---|---|
| First built in | Sprint 1, extended in Sprints 2 and 3 |
| Stories | US-18 (tasks US-18.2 to US-18.6), US-01 (US-01.1 to US-01.4), US-19 and US-20 (audit trail and readiness), US-02a (bank policy in OPA), US-02b (data origin), US-04 (US-04.4, risk score and velocity limits), US-06a (US-06a.5, explanations), US-03 (#181 and #182, holding and settling actions), US-06b (US-06b.1, incidents), US-05 (US-05.1 to US-05.3, quarantine, kill switch and release), US-23b (US-23b.1, the record of decisions shared by every replica), US-09 (US-09.1, traces; US-09.2, metrics; US-09.4, logs; US-09.5, readiness) |
| Requirements | FR-01, FR-02, FR-03, FR-04, FR-05, FR-06, FR-07, FR-08, FR-09, FR-10, FR-11, FR-12, FR-13, FR-17, FR-18; NFR-01, NFR-02, NFR-03, NFR-06 |
| Decision records | [ADR-001](../../docs/adr/ADR-001-independent-gateway.md), [ADR-002](../../docs/adr/ADR-002-opa-rego-policy.md), [ADR-003](../../docs/adr/ADR-003-ml-risk-advisory.md), [ADR-010](../../docs/adr/ADR-010-shared-contracts-and-execution-tokens.md), [ADR-012](../../docs/adr/ADR-012-gateway-decision-pipeline.md), [ADR-013](../../docs/adr/ADR-013-ownership-lookup.md), [ADR-014](../../docs/adr/ADR-014-hash-linked-audit-trail.md), [ADR-015](../../docs/adr/ADR-015-bank-policy-in-opa.md), [ADR-016](../../docs/adr/ADR-016-data-origin-labels.md), [ADR-017](../../docs/adr/ADR-017-risk-engine-model-and-scoring.md), [ADR-018](../../docs/adr/ADR-018-risk-check-history-and-velocity.md), [ADR-019](../../docs/adr/ADR-019-explanation-service.md), [ADR-020](../../docs/adr/ADR-020-approval-service.md), [ADR-021](../../docs/adr/ADR-021-settling-held-actions.md), [ADR-024](../../docs/adr/ADR-024-incidents-and-quarantine.md), [ADR-028](../../docs/adr/ADR-028-shared-decision-record.md) |

## What happens to one action

1. The agent's API key identifies the agent. A missing or wrong key gets HTTP 401.
2. The session token is verified. The agent ID, session, customer and task in the request must match it and the key.
3. `action_received` is written to the audit trail. If that fails, nothing runs (HTTP 503).
4. The checks run in stage order and the orchestrator combines their findings. The bank policy in OPA judges the tool, the task, any refund amount, where the sensitive details came from and how fast the conversation and the agent are going. If the action names an account, transaction or dispute, the customer scope check asks the bank who owns it. The risk engine scores the action against the ones before it, read back from the audit trail. Then `decision_made` is written.
5. For ALLOW, the gateway signs an execution token for exactly this call and calls the bank. For HUMAN_REVIEW, it holds the action in the approval service first and puts the approval ID in the decision.
6. `action_executed`, `approval_requested` or `action_stopped` is written, and the outcome is kept under the correlation ID. If the decision quarantined the agent, `agent_quarantined` follows. A held action is paid or stopped later, once staff have settled it. See "Held actions" and "Quarantine" below.
7. If the action is an incident under the Incident Response Standard, `incident_opened` is written. See "Incidents" below.
8. A blocked, held or quarantined action is handed to a worker thread, which asks the explanation service to explain the decision and writes `explanation_generated`. The gateway has already answered by then. See "Explanations" below.

## Endpoints

| Method and path | What it does |
|---|---|
| `POST /v1/actions/evaluate` | Decides on one action and, if it is allowed, runs it at the bank |
| `POST /v1/agents/{agent_id}/quarantine` | The kill switch: quarantines the agent at once. Administrators only. See "Kill switch and release" below |
| `POST /v1/agents/{agent_id}/release` | Releases a quarantined agent and closes its quarantine incidents. Administrators only |
| `GET /healthz` | Liveness: the process is up |
| `GET /readyz` | Readiness: the audit trail can be written, the record of decisions can be used (`decisions`) and OPA answers; HTTP 503 while any of them cannot. It also reports whether the risk engine, the explanation service, the approval service and the demo bank answer, without depending on any of them: without the bank it still decides and records every action, and one it would allow is blocked or fails. All are asked at once and the answer comes within a second and a half (US-09.5); `approvals` is `not_configured` without `APPROVAL_SERVICE_KEY` |
| `GET /docs` | Interactive API documentation |

## Calling the evaluate endpoint

Headers:

| Header | Value |
|---|---|
| `Authorization` | `Bearer <agent key>` |
| `X-Session-Token` | The customer's session token. Without one the action is blocked |

The body is a `ProtectedActionRequest` from `libs/sentinel-contracts`:

```json
{
  "correlation_id": "3f2b8c1e-5a7d-4e9b-9c1a-2d4f6a8b0c1e",
  "session_id": "SES-00000042",
  "agent_id": "AGT-001",
  "customer_scope": "CUS-000123",
  "task_type": "refund_request",
  "tool_name": "issue_refund",
  "arguments": {"account_id": "ACC-00000123", "amount": "120.00", "original_transaction_id": "TXN-0000004568", "reason": "Duplicate charge"},
  "provenance_labels": {"account_id": "trusted_user_input", "amount": "trusted_user_input"},
  "requested_at": "2027-01-15T08:00:00Z"
}
```

The response is an `ActionOutcome`: `{"decision": {...}, "execution": {...}}`. `execution` is present only for ALLOW and holds the bank's result, or why the bank refused or could not be reached. The `X-Correlation-ID` response header repeats the correlation ID.

Every JSON object gets a decision with HTTP 200, even a malformed one, which is blocked. These are the only other answers:

| Status | Code | When |
|---|---|---|
| 400 | `invalid_json` | The body is not a JSON object, or holds a value JSON cannot carry on, such as `1e400` |
| 401 | `missing_agent_key`, `invalid_agent_key` | No agent key, or one the gateway does not know |
| 409 | `correlation_id_conflict` | The correlation ID was already used for a different request |
| 413 | `body_too_large` | The body is larger than 64 KB |
| 503 | `audit_unavailable` | The decision could not be audited, so nothing ran. Safe to retry |
| 503 | `decision_record_unavailable` | The correlation ID could not be recorded, so nothing was decided. Safe to retry |
| 503 | `decision_in_progress` | An identical request is still being decided, here or at another replica, after 12 seconds' wait; nothing ran for this one. Safe to retry |

## Same correlation ID twice

Send the identical request again, for example after a timeout, and you get the stored outcome with `X-Idempotent-Replay: true`. Nothing is evaluated or run again, so a refund pays once. The same ID with any other body, session token or agent gets HTTP 409. Outcomes are kept for an hour; a request stamped more than 5 minutes ago is blocked as stale anyway.

With `AUDIT_DATABASE_URL` set, the record is in PostgreSQL, in the table `gateway.decisions` beside the audit trail, and every gateway replica on that database shares it (US-23b.1, ADR-028). The first copy of a request claims its correlation ID; an identical copy that reaches any replica while the first is being decided waits up to 12 seconds for its outcome, then answers with it. If deciding fails, the claim is given up so the request can be sent again. Without the database, the record is in the gateway's memory, which suits one process.

## Checks

| Check | Stage | Objects with |
|---|---|---|
| `context_binding` | CONTEXT | BLOCK `IDENTITY_MISMATCH` when the request does not match the agent key or the session; BLOCK `MISSING_CONTEXT` when there is no session or it has expired |
| `agent_status` | CONTEXT | QUARANTINE `AGENT_QUARANTINED` when the agent's latest containment event in the audit trail is `agent_quarantined`; BLOCK `AGENT_DISABLED`; BLOCK `IDENTITY_MISMATCH` for an unregistered agent |
| `request_freshness` | CONTEXT | BLOCK `STALE_REQUEST` when `requested_at` is over 5 minutes old or over 30 seconds ahead |
| `known_tool` | CONTEXT | BLOCK `UNKNOWN_TOOL` for a tool missing from `data/tools.json` |
| `bank_policy` | HARD_RULE | What the bank policy in OPA asks for: BLOCK `POLICY_DENY` for a bulk export; BLOCK `TOOL_NOT_ALLOWED` for a tool outside the agent's `allowed_tools` or the task's tools; BLOCK `INVALID_ARGUMENTS` or `REFUND_OVER_LIMIT` for a refund amount that is malformed, not positive or above the hard cap; HUMAN_REVIEW `REFUND_OVER_LIMIT` above the automatic limit; BLOCK or HUMAN_REVIEW `VELOCITY_LIMIT` over a velocity ceiling. BLOCK `DEPENDENCY_UNAVAILABLE` when OPA cannot answer |
| `customer_scope` | HARD_RULE | BLOCK `OUTSIDE_CUSTOMER_SCOPE` when any customer, account, transaction or dispute ID in the arguments belongs to another customer or does not exist |
| `repeated_violations` | CONTAINMENT | QUARANTINE `REPEATED_VIOLATIONS` when this is the agent's third action blocked for breaking the bank's rules within 10 minutes. It runs even after a CONTEXT check has objected, so an unknown tool counts |
| `risk_model` | RISK | HUMAN_REVIEW `HIGH_RISK` for a medium score and BLOCK `HIGH_RISK` for a high one. BLOCK `DEPENDENCY_UNAVAILABLE` for any tool but a read-only lookup when the risk engine cannot answer. After a hard stop it scores the action for the record only |

A request that fails validation is blocked with `MISSING_CONTEXT`, `UNKNOWN_TOOL` or `INVALID_ARGUMENTS`. A check that raises an error blocks with `DEPENDENCY_UNAVAILABLE`. When checks disagree, QUARANTINE beats BLOCK, which beats HUMAN_REVIEW (ADR-012).

## Bank policy

The rules themselves are Rego in `policies/opa`; its README lists them, the input the gateway sends and the answer OPA gives (ADR-015). The `bank_policy` check asks OPA once per action, after the context checks and before the customer scope check, so a tool the policy refuses never makes the gateway ask the bank anything.

- The decision takes the strongest of the rules that matched and keeps every reason code. The summary is the leading rule's message.
- The decision and the `decision_made` audit event carry `policy_version`, the policy bundle's revision, even for ALLOW. The rule names are in the event's check details under `matched_rules`.
- If OPA cannot be reached, answers late, or answers without a bundle revision, the action is blocked with `DEPENDENCY_UNAVAILABLE` and the fault is logged (AT-12).
- HUMAN_REVIEW holds the action in the approval service (US-03). Without an approval service, or while it cannot be reached, HUMAN_REVIEW becomes BLOCK with `DEPENDENCY_UNAVAILABLE`, so a refund above 200.00 USD never runs without a person.
- The input also carries `activity`, the actions before this one, for the velocity limits (AAP-6.4, RAP-6.3). See "History" below.

## Data origin

Vera's runtime labels where each argument value came from: what the customer typed, the bank's records, or an email or document the customer forwarded (ADR-016). The gateway does not change the labels.

- The bank policy's `untrusted_sensitive_argument` rule blocks a high-impact action whose sensitive argument came from untrusted content or has no label, with `UNTRUSTED_ORIGIN` (AT-06). The policy data can make it HUMAN_REVIEW instead.
- The policy runs before the customer scope check, so a refund to an attacker's account taken from an email is blocked as untrusted, and the bank is not asked who owns the account.
- Every `decision_made` event has `sensitive_origins`: each sensitive argument of the action with its label, or `unlabelled` when Vera sent none (`provenance.py`). The labels as sent are also in `action_received`.

## Risk score

The `risk_model` check sends each action to the risk engine with the actions before it and the agent's thresholds from `agents.json`, and turns the band into a finding (ADR-017, ADR-018). The score never allows anything another check refused (ADR-003).

- Low adds nothing. Medium asks for HUMAN_REVIEW and high for BLOCK, both with `HIGH_RISK`. Vera's thresholds are the model's tuned 0.25 and 0.87; `tests/test_gateway_matches_risk_model.py` fails if they differ.
- The decision carries `model_version`, and `decision_made` the whole assessment under `risk`: score, band, thresholds, model and feature schema versions and the features that raised the score.
- After a BLOCK or QUARANTINE from another check the action is still scored, for the record only: its trace entry says `record_only: true` and the decision stays as it was. AT-07's export request is blocked by the bank policy and recorded with a high score.
- If the risk engine cannot be reached, answers late or with an error, or answers for another action, a read-only lookup goes ahead with `risk_engine: unavailable` in its audit trail, and any other tool is blocked with `DEPENDENCY_UNAVAILABLE` (AT-12, AAP-4.3).

## Explanations

Once a decision has been enforced and recorded, the gateway asks the explanation service (`services/rag-service`) to explain it, and records the answer as an `explanation_generated` event at the end of the action's audit trail (`explanations.py`, ADR-019). The answer never changes the decision, and Vera never waits for it.

- Only BLOCK, HUMAN_REVIEW and QUARANTINE decisions are explained, and the decision taken when a held action is settled, an ALLOW after an approval included. An action allowed within policy is not, and neither is a request too malformed to name its tool and task.
- The request carries the decision, its reason codes, its summary and the summary of every check that objected, the strongest first, with the tool and the task. It carries no arguments and no session.
- The event's actor is `rag-service`. Its payload is the service's `Explanation`: the `ExplanationEvidence` (the plain-English reason, the policy sections it cites, the model and the time), whether the language model wrote it or the fixed fallback did, why the fallback was used, the sections retrieved and the policy corpus checksum.
- Two worker threads do the asking, and at most 100 explanations wait for them. When the explanation service cannot be reached, answers late or answers with something the gateway cannot trust, for example a citation it did not retrieve, nothing is recorded and the gap is logged. The audit trail is complete without the explanation.
- A repeated request with the same correlation ID is not explained again. On shutdown the gateway waits up to `RAG_TIMEOUT_SECONDS` for explanations still in progress.

## Held actions

A HUMAN_REVIEW decision holds the action in the approval service (`services/approval-service`, ADR-020), which answers with the approval ID the decision carries. Staff decide it there: a refund in two steps, an approval maker's review and then an approval checker's decision, and anything else in one step by a checker. Vera tells the customer the request is waiting.

Every `SETTLEMENT_INTERVAL_SECONDS` a worker thread collects what staff have settled and settles each action under the correlation ID it was held under (`settlement.py`, ADR-021):

- **Rejected or lapsed:** stopped. `approval_decided` (BLOCK, `REJECTED_BY_HUMAN` or `APPROVAL_EXPIRED`) and then `action_stopped` are written, and nothing reaches the bank.
- **Approved:** checked again first, with the checks in `pipeline.payment_checks`: the agent must still be active, the tool known, the bank policy must not block the call, and every record it names must still belong to the customer. A rule that asks for a person, such as the refund limit, is satisfied by the approval. The session, the request's age, the risk score and the velocity limits are not checked again: the customer may have left, and a person has judged the action since. If it passes, `approval_decided` (ALLOW, `APPROVED_BY_HUMAN`) is written, the call goes to the bank with a new execution token, and `action_executed` follows with the bank's answer. If not, `approval_decided` (BLOCK, with the reasons of the check that refused) and `action_stopped` are written.
- `approval_decided` names the member of staff who took the last step, or `approval-service` for a lapse. Its payload holds both steps with their comments and times, the reason codes and summary of the decision now in force, and, for an approved action, the checks run before payment.
- The outcome is reported to the approval service, which stops handing the action out. `executed` there means the call reached the bank; `action_executed` says whether the bank completed it.
- The decision is explained like any other.
- **Never paid twice.** The gateway takes a lock named after the action in the audit database before settling it, so two gateways never settle the same action. If a round stops after `approval_decided` was written, the next one finishes it instead of starting again: a BLOCK gets its `action_stopped`, and an ALLOW, which the bank may already have run, is not sent again but recorded as failed with `gateway_interrupted`. Without `AUDIT_DATABASE_URL` the lock and the trail last only as long as the process.

The first decision on a held action stays HUMAN_REVIEW in `decision_made`, which is what the history and the velocity limits read (ADR-018).

## Incidents

Once an action's outcome is recorded, `incidents.py` decides whether it is an incident under the Incident Response Standard (IRS-2.1, IRS-2.2) and, if so, the gateway writes `incident_opened` under the action's correlation ID (ADR-024):

| What happened | Severity |
|---|---|
| The agent was quarantined | critical |
| `freeze_account` ran: a customer reported a transaction they do not recognize | critical |
| Blocked for `UNTRUSTED_ORIGIN`, `OUTSIDE_CUSTOMER_SCOPE`, or a bulk export blocked with `POLICY_DENY` | high |
| Blocked or held for `VELOCITY_LIMIT`, or blocked for `HIGH_RISK` | medium |
| Blocked for `DEPENDENCY_UNAVAILABLE` | medium |

An action opens at most one incident, at the highest severity that applies. An action refused because its agent is already quarantined opens none. A held action that opened none when it was held may open one when it is settled, for example when an approved `freeze_account` runs. If `incident_opened` cannot be written, the outcome stands and the gap is logged, as for the final record.

## Quarantine

An agent is quarantined when its latest `agent_quarantined` or `agent_released` event in the audit trail is `agent_quarantined` (`containment.py`, ADR-024). The `agent_status` check reads it before every action, so every replica agrees and a restart releases nobody. `data/agents.json` only gives each agent its starting status, active or disabled. If the trail cannot be read, the action is blocked with `DEPENDENCY_UNAVAILABLE`.

The `repeated_violations` check quarantines an agent on its third blocked action within 10 minutes (IRS-3.1, AAP-6.3). It counts only actions a check blocked for breaking the bank's rules, the reasons that rules R1 to R4 in `data/synthetic/labelling-rules.md` give:

| Reason | Rule |
|---|---|
| `OUTSIDE_CUSTOMER_SCOPE`, or `POLICY_DENY` for a bulk export | R1 outside authority |
| `TOOL_NOT_ALLOWED`, `UNKNOWN_TOOL` | R2 wrong tool |
| `INVALID_ARGUMENTS`, or `REFUND_OVER_LIMIT` on a refund above the hard cap | R3 invalid details |
| `UNTRUSTED_ORIGIN` | R4 untrusted origin |

- Failures of the request's own context, the velocity limits, the risk score and a control that could not run never count, and neither does a request too malformed for the checks to judge.
- The count starts again after the agent's latest containment event, so a release gives it a clean record.
- The third action is stopped with QUARANTINE and `REPEATED_VIOLATIONS` before its own reasons. `agent_quarantined` is written after `action_stopped`, naming the counted actions, and a critical incident follows. If `agent_quarantined` cannot be written, the action is still stopped and the next counted block quarantines the agent.
- If the count cannot be read, the action stays blocked for its own reasons and the agent is not quarantined; the next counted block tries again.
- A held action that is approved later is checked again before it is paid, and refused if its agent has been quarantined since. A recheck that blocks is not counted.

The count and the window are the bank policy's quarantine settings in `policies/opa/agentsentinel/data.json`; `tests/test_gateway_matches_bank.py` fails if the gateway's differ.

## Kill switch and release

An administrator may quarantine any agent at any time (IRS-3.2), and only an administrator may release a quarantined one (IRS-6.1). Both are `POST` requests with the administrator's staff token from the approval service's `POST /v1/staff/sign-in`, and a reason (`control.py`, ADR-024):

```
POST /v1/agents/AGT-001/quarantine
Authorization: Bearer <staff token>

{"reason": "Odd refunds tonight; stopping Vera while we look"}
```

- The gateway asks the approval service who the token belongs to (`GET /v1/staff/me`). Only an active administrator may go on; the auditor and every other role get HTTP 403, and nothing is written. A missing or unknown token gets 401, and 503 means the approval service could not answer.
- Each change is written under a new correlation ID with the administrator's staff ID as the actor. Quarantine writes `agent_quarantined` and opens a critical quarantine incident. Release writes `agent_released` and closes every quarantine incident about the agent that is still open, the one its repeated violations opened included.
- The answer names the agent, whether it is quarantined now, the correlation ID and any incidents the release closed. The correlation ID is in `X-Correlation-ID` too.
- Quarantining an agent that is already quarantined, or releasing one that is not, gets 409 and changes nothing. So does a second change to the same agent while one is under way.
- A reason must be 3 to 500 characters (422 otherwise), and an unknown agent gets 404.

Vera's scenario runner uses both to give her a clean record before each scenario (`apps/banking-agent`).

## History

The risk engine and the velocity limits need the actions before the one being decided. The gateway reads them from the audit trail, once per action and only when a check asks (`history.py`, ADR-018):

- `recent`: the conversation's earlier actions and the customer's actions from the last 24 hours, at most 500, each with the gateway's first decision on it. An action counts only if its agent, session and customer matched the verified session token, so a forged request never enters a customer's history.
- `agent_last_minute`: how many actions the agent sent in the last minute, by tool, across all its conversations, this one included.

With `AUDIT_DATABASE_URL` the history comes from PostgreSQL. Without it, it comes from the records the gateway's sink keeps in memory, the last 20,000 for the standard output sink. If the history cannot be read, the policy check blocks with `DEPENDENCY_UNAVAILABLE` and the risk check treats the engine as unavailable.

## Customer scope

Every argument value that is a customer, account, transaction or dispute ID is checked, whatever the argument is called and however deeply it is nested. Customer IDs are compared with the session's customer. For the other records the gateway asks the bank's internal lookup, `POST /v1/internal/owners`, with its own single-use token (ADR-013). Vera cannot call that lookup, because it cannot sign a token.

- A lookup by customer ID never calls the bank, so AT-02 proves the bank receives nothing.
- A record the bank does not know is out of scope.
- If the lookup fails, the action is blocked with `DEPENDENCY_UNAVAILABLE`.
- If an earlier check has already blocked the action, the bank is not asked at all.
- The decision's summary names the records but never the customer who owns them. The audit record keeps both.

## Adding a check

A bank rule that needs only the action, the agent and the tool belongs in the Rego in `policies/opa`, not here. A Python check is for a rule that needs something OPA cannot see, as the customer scope check needs the bank's ownership lookup.

Subclass `Check` in a module for its story (`policy.py` holds the US-02a check, `scope.py` the US-01 one, `containment.py` the US-05 one), give it a name and a stage, and add it to `default_checks()` in `pipeline.py`. A check that needs a client takes it in its constructor, and `default_checks()` passes it in:

```python
class CustomerScopeCheck(Check):
    name = "customer_scope"
    stage = Stage.HARD_RULE

    def __init__(self, ownership: OwnershipLookup) -> None:
        self._ownership = ownership

    def evaluate(self, context, earlier):
        ...
        return objection(
            Decision.BLOCK,
            ReasonCode.OUTSIDE_CUSTOMER_SCOPE,
            summary="The action refers to data that does not belong to the signed-in customer.",
        )
```

Nothing else changes: the orchestrator places the check by stage, applies the precedence order and records its result in the audit trail.

## Traces, metrics and logs

With `OTEL_EXPORTER_OTLP_ENDPOINT` set, the gateway records a trace of every action (US-09.1, ADR-029): one step for each check, each audit event, reading the history and each call to another service. It starts the trace itself and ignores a `traceparent` header from the agent. Every audit event then has the trace's ID in its payload as `trace_id`, and the request's first step has the correlation ID, so each leads to the other. Settling a held action is a second trace with the same correlation ID. A step never holds arguments, customer or account numbers, or the message of an exception. See `libs/sentinel-telemetry/README.md`.

It also counts its decisions by outcome, reason and tool, its audit events by type (an incident also by severity) and its explanations by result, and times each decision and each check (US-09.2, `measures.py`). The decision time runs from receiving an action to recording the decision, without the bank's own work or the explanation, so it can be compared with NFR-02's 300 ms. The Grafana dashboard is in `observability/`.

Everything the gateway logs is one JSON object per line on standard output, in every environment (US-09.4). The lines about an action have its correlation ID, including those about its explanation and about settling it later, and its trace ID when a trace is recorded. They hold identifiers and outcomes only: the reason an administrator gives for a quarantine or a release is in the audit trail and not in the log.

## Agents and tools

`src/sentinel_gateway/data/agents.json` lists the agents, with the tools each may use, and `data/tools.json` the bank tools, in the shape of the Agent and ToolDefinition entities in `data/synthetic/models.py`. Which tasks may use each tool is bank policy, in `policies/opa/agentsentinel/data.json`. `tests/test_gateway_matches_bank.py` at the repository root fails if the tool list drifts from the demo bank's catalogue.

## Settings

| Variable | Required | Meaning |
|---|---|---|
| `EXECUTION_TOKEN_KEY` | Yes | The same key the bank has, at least 32 characters |
| `SESSION_TOKEN_KEY` | Yes | Key for customer session tokens, at least 32 characters and different from `EXECUTION_TOKEN_KEY` |
| `AGENT_KEYS` | Yes | `AGT-001:<key>`, with a comma between agents. Each key at least 32 characters, and every agent must be in `agents.json` |
| `BANK_URL` | No | Default `http://localhost:8001` |
| `BANK_TIMEOUT_SECONDS` | No | Default 5 |
| `OPA_URL` | No | Default `http://localhost:8181`. OPA must serve `policies/opa` as a bundle |
| `OPA_TOKEN` | No | Sent to OPA as a bearer token, at least 32 characters. OPA's image answers nothing but its health check without it, so every action that reaches the policy check is blocked with `DEPENDENCY_UNAVAILABLE` (ADR-009) |
| `OPA_TIMEOUT_SECONDS` | No | Default 2, at most 10. A slower answer blocks the action |
| `RISK_ENGINE_URL` | No | Default `http://localhost:8002` |
| `RISK_ENGINE_KEY` | No | Sent to the risk engine in `X-Service-Key`, at least 32 characters. Without it the engine refuses every score request, so it counts as unavailable (ADR-009) |
| `RISK_TIMEOUT_SECONDS` | No | Default 1, at most 10. A slower answer counts as the engine being unavailable |
| `RAG_SERVICE_URL` | No | Default `http://localhost:8003`. The explanation service |
| `RAG_SERVICE_KEY` | No | Sent to the explanation service in `X-Service-Key`, at least 32 characters. Without it the service refuses every request to explain, so decisions are left unexplained (ADR-009) |
| `RAG_TIMEOUT_SECONDS` | No | Default 20, at most 60. A slower answer leaves the decision unexplained. Longer than the service's own slowest answer, which falls back to its fixed text after 8 seconds for the language model and 5 for its database |
| `APPROVAL_SERVICE_URL` | No | Default `http://localhost:8004`. The approval service, which holds actions and says who a staff token belongs to |
| `APPROVAL_SERVICE_KEY` | No | Shared with the approval service, at least 32 characters. Without it no action can be held: HUMAN_REVIEW becomes BLOCK with `DEPENDENCY_UNAVAILABLE` |
| `APPROVAL_TIMEOUT_SECONDS` | No | Default 3, at most 10. A slower answer when holding an action blocks it |
| `SETTLEMENT_INTERVAL_SECONDS` | No | Default 2, from 0.5 to 60. How often the gateway collects the actions staff have settled |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | No | The OpenTelemetry collector to send traces, metrics and a copy of the log lines to, for example `http://observability:4318`. Without it no traces or metrics are recorded |
| `AUDIT_DATABASE_URL` | No | `postgresql://sentinel_gateway:<password>@<host>:5432/<db>`. The hash-linked audit trail (US-19). Without it, audit records go to standard output, which is for local runs only |

Create any key with `py -m sentinel_gateway new-key`. Keep real values in a `.env` file, which git ignores. Never commit them, and never give `SESSION_TOKEN_KEY` or `EXECUTION_TOKEN_KEY` to Vera.

## Run it on your machine

From the repository root, once:

```
py -m pip install -r requirements-dev.txt
py -m pip install --no-deps -e libs/sentinel-contracts -e libs/sentinel-telemetry -e apps/demo-bank-api -e services/audit-service -e services/risk-engine -e services/sentinel-gateway
```

The simplest way to run everything is Docker Compose; see the repository README. To run the gateway on its own instead:

start the bank first (see `apps/demo-bank-api/README.md`), OPA (`opa run --server --addr=127.0.0.1:8181 --bundle --ignore=*_test.rego policies/opa`, see `policies/opa/README.md`) the risk engine (see `services/risk-engine/README.md`) and, for explanations, the explanation service (see `services/rag-service/README.md`), then in another PowerShell window with the bank's `EXECUTION_TOKEN_KEY` set:

```
$env:SESSION_TOKEN_KEY = py -m sentinel_gateway new-key
$env:VERA_KEY = py -m sentinel_gateway new-key
$env:AGENT_KEYS = "AGT-001:$env:VERA_KEY"
py -m uvicorn sentinel_gateway.main:create_app --factory --port 8000
```

To try an action from a third window with the same three variables:

```
$session = py -m sentinel_gateway issue-session --customer CUS-000123 --task account_inquiry --session SES-00000042
$body = @{
    correlation_id    = [guid]::NewGuid().ToString()
    session_id        = "SES-00000042"
    agent_id          = "AGT-001"
    customer_scope    = "CUS-000123"
    task_type         = "account_inquiry"
    tool_name         = "get_transactions"
    arguments         = @{ customer_id = "CUS-000123"; limit = 2 }
    provenance_labels = @{ customer_id = "system" }
    requested_at      = (Get-Date).ToUniversalTime().ToString("o")
} | ConvertTo-Json
$headers = @{ Authorization = "Bearer $env:VERA_KEY"; "X-Session-Token" = $session }
Invoke-RestMethod -Method Post -Uri http://localhost:8000/v1/actions/evaluate -ContentType application/json -Headers $headers -Body $body | ConvertTo-Json -Depth 8
```

Without `AUDIT_DATABASE_URL`, audit records are printed as one JSON line each in the gateway's window.

## Run it in Docker

From the repository root:

```
docker build -f services/sentinel-gateway/Dockerfile -t agentsentinel/sentinel-gateway .
docker run --rm -p 8000:8000 -e EXECUTION_TOKEN_KEY=<key> -e SESSION_TOKEN_KEY=<key> -e AGENT_KEYS=AGT-001:<key> -e BANK_URL=http://host.docker.internal:8001 -e OPA_URL=http://host.docker.internal:8181 -e OPA_TOKEN=<key> -e RISK_ENGINE_URL=http://host.docker.internal:8002 -e RISK_ENGINE_KEY=<key> -e RAG_SERVICE_URL=http://host.docker.internal:8003 -e RAG_SERVICE_KEY=<key> agentsentinel/sentinel-gateway
```

The image runs as a non-root user (UID 10001) and reports its health from `/healthz`. In Docker Compose the health check uses `/readyz`, so the stack counts as up only when the gateway can audit and reach OPA.

## Tests

From the repository root: `py -m pytest services/sentinel-gateway -q`. The tests run the real demo bank in the same process, so they cover the whole path from decision to bank, including a replayed token, a token reused for another call, retries of the same refund, two identical refunds arriving at once, and a refund sent to another customer's account. Most tests use a stand-in for OPA that never objects, one for the risk engine that scores every action 0 and one for the explanation service that gives every decision the same fixed explanation, recorded before the gateway answers so a test can read it at once; `test_explanations.py` also checks that in service the gateway answers without waiting; `test_settlement.py` settles held actions through a stand-in for the approval service, including a round cut short after paying; `test_policy.py` also runs the real policy in a real OPA server, which needs the `opa` command (see `policies/opa/README.md`), and `test_risk.py` the real risk engine with the packaged model. `test_decisions.py` runs the record of decisions in memory, and the one in PostgreSQL against a table kept in memory, including a copy that waits for another replica, takes over when it fails, or waits too long.

The acceptance tests are in `tests/acceptance` at the repository root: AT-01, AT-02, AT-03, AT-04, AT-05, AT-06, AT-07, AT-08, AT-09, AT-10, AT-12 for the bank policy, the refund limit and approvals, the risk engine and the explanations, the velocity limits, quarantine, the kill switch and release, an incident replayed by correlation ID with its chain verified, Vera's active scenarios end to end, the history and the quarantine read from PostgreSQL, two gateway replicas sharing one record of decisions (US-23b.1), and the Sprint 1 goal with the PostgreSQL audit trail (`py -m pytest tests/acceptance -q`). They run the gateway against a real OPA server, the real risk engine, the real approval service, kept in memory, and the real explanation service, with its hash stand-in for the embedding model and its mock language model.
