# Architecture decision records

An architecture decision record (ADR) captures one significant design decision: the situation, the choice, the options turned down and what the choice costs. ADR-001 to ADR-008 come from Appendix F of the approved proposal and were recorded in Sprint 0 (story US-14). Later ones are recorded when a sprint makes a new decision.

| ADR | Decision | Status |
|---|---|---|
| [ADR-001](ADR-001-independent-gateway.md) | Independent gateway between the agent and protected tools | Accepted |
| [ADR-002](ADR-002-opa-rego-policy.md) | OPA and Rego for deterministic policy | Accepted |
| [ADR-003](ADR-003-ml-risk-advisory.md) | Machine learning risk is advisory to hard policy | Accepted |
| [ADR-004](ADR-004-rag-explains-after-decision.md) | RAG explains after the decision | Accepted |
| [ADR-005](ADR-005-postgresql-pgvector.md) | PostgreSQL with pgvector | Accepted |
| [ADR-006](ADR-006-dual-deployment-profile.md) | Dual deployment profile | Accepted |
| [ADR-007](ADR-007-external-llm-adapter.md) | External LLM through a provider-neutral adapter | Accepted |
| [ADR-008](ADR-008-synthetic-data-only.md) | Synthetic banking data only | Accepted |
| [ADR-009](ADR-009-render-free-tier.md) | Public hosting on Render's free tier: the same images, service keys and a database recreated before grading | Accepted |
| [ADR-010](ADR-010-shared-contracts-and-execution-tokens.md) | Shared contracts and HMAC-signed single-use execution tokens | Accepted |
| [ADR-011](ADR-011-demo-bank-in-memory.md) | The demo bank keeps its data in memory | Accepted |
| [ADR-012](ADR-012-gateway-decision-pipeline.md) | Gateway decision pipeline, caller identity and idempotent outcomes | Accepted |
| [ADR-013](ADR-013-ownership-lookup.md) | The gateway checks record ownership with the bank | Accepted |
| [ADR-014](ADR-014-hash-linked-audit-trail.md) | The hash-linked audit trail in PostgreSQL | Accepted |
| [ADR-015](ADR-015-bank-policy-in-opa.md) | How the gateway asks OPA, and what it records | Accepted |
| [ADR-016](ADR-016-data-origin-labels.md) | Where data-origin labels come from, and what the gateway does with them | Accepted |
| [ADR-017](ADR-017-risk-engine-model-and-scoring.md) | The risk engine: what it is trained on, how the model ships, and how it scores | Accepted |
| [ADR-018](ADR-018-risk-check-history-and-velocity.md) | The gateway's risk check, the history it reads and the velocity limits | Accepted |
| [ADR-019](ADR-019-explanation-service.md) | The explanation service: retrieval, the language model, citation checks and the fallback | Accepted |
| [ADR-020](ADR-020-approval-service.md) | The approval service: staff accounts, the two-step decision, lapsing, and how the gateway collects outcomes | Accepted |
| [ADR-021](ADR-021-settling-held-actions.md) | Settling held actions: the check before payment, and never paying twice | Accepted |
| [ADR-022](ADR-022-dashboard-approval-screens.md) | The dashboard: server-rendered pages, the sign-in cookie, and reading the audit trail | Accepted |
| [ADR-023](ADR-023-auditor-role.md) | The auditor role: every record in full, without an administrator's rights | Accepted |
| [ADR-024](ADR-024-incidents-and-quarantine.md) | Incidents and quarantine: recorded in the audit trail, counted from it, and controlled by administrators | Accepted |
| [ADR-025](ADR-025-incident-timeline.md) | Incident timeline: built from the audit trail and served by the dashboard | Accepted |
| [ADR-026](ADR-026-kubernetes-profile.md) | Kubernetes profile: k3d, Kustomize, and the same images and settings as Compose | Accepted |
| [ADR-027](ADR-027-render-blueprints.md) | Render Blueprints: the database first, keys made by Render, and the main tag | Accepted |
| [ADR-028](ADR-028-shared-decision-record.md) | The gateway's record of decisions in PostgreSQL, shared by every replica | Accepted |
| [ADR-029](ADR-029-observability.md) | Traces, metrics and logs with OpenTelemetry, shown in Grafana on Docker Compose | Accepted |
| [ADR-030](ADR-030-vera-live-mode.md) | Vera's live mode: a language model plans, and everything after the plan stays the same | Accepted |
| [ADR-031](ADR-031-text-in-bank-records.md) | Text that someone else wrote inside a bank record is untrusted | Accepted |
| [ADR-032](ADR-032-agentdojo-benchmark.md) | How AgentSentinel is measured with AgentDojo | Accepted |

## When to write a new ADR

Write one when a change affects a security boundary, persistence, an external service or deployment. This is the rule in the proposal's change control section and in the working agreement.

1. Copy `template.md` to `ADR-0NN-short-title.md` with the next number.
2. Fill it in and set the status to Proposed.
3. Open a pull request. Once a Code Owner and the Product Owner approve, set the status to Accepted and add a row to the table above.
4. Never rewrite an accepted ADR. If a decision changes, write a new ADR and mark the old one as Superseded by the new number.
