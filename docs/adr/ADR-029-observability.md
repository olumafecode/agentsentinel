# ADR-029: Traces, metrics and logs with OpenTelemetry, shown in Grafana on Docker Compose

| | |
|---|---|
| Status | Accepted |
| Date | 2026-12-22 |
| Deciders | Product Owner, Scrum Master, Code Owners |
| Requirements | FR-15, FR-19, NFR-04, NFR-11 |
| Stories | US-09 (UC-12) |

## Context

US-09 asks for three things: a metrics dashboard with request rate, error rate, p95 latency, saturation and decisions by outcome; a trace ID and a correlation ID that link logs, traces and audit events; and readiness that turns false when a dependency stops. The correlation ID already joins an action's audit events, its approval and the services' log lines. Nothing shows how long each check took, or which service a slow or failed request was waiting for.

The architecture names OpenTelemetry, Prometheus and Grafana. The Sprint 4 refinement placed Prometheus and Grafana in Docker Compose only: Render's free tier has no room for them (ADR-009, ADR-027), and the Kubernetes profile is there to show probes, scaling and network rules (ADR-026).

FastAPI, which every service uses, has OpenTelemetry support built in. It is off until the service is given somewhere to send its data.

## Decision

**One library.** `libs/sentinel-telemetry` turns FastAPI's support on, adds the steps inside a request, and passes the trace on to the next service in the W3C `traceparent` header. The gateway, the demo bank, the risk engine, the explanation service, the approval service and the dashboard use it. Vera does not: she is the agent being governed, not part of the control plane.

**On only where a collector is set.** A service records traces when `OTEL_EXPORTER_OTLP_ENDPOINT`, OpenTelemetry's own setting, names a collector. Without it, the OpenTelemetry SDK is not even loaded. `docker-compose.observability.yml`, an optional second Compose file, sets it. `docker-compose.yml`, the Kubernetes profile and the public demo do not, so they run as before.

**One container for the tools.** The second file starts `grafana/otel-lgtm`, an image Grafana Labs makes for development and demonstrations. It holds an OpenTelemetry collector, Tempo for traces, Prometheus for metrics, Loki for logs, and Grafana. The services push to it, so no service opens a metrics address. Grafana asks for no sign-in in this image, so it is published on 127.0.0.1 only.

**What is traced.**

- Every request a service receives, except health checks and the gateway's question, every two seconds, whether staff have decided anything.
- In the gateway, each check, each audit event, reading the history, and each call to another service. In the explanation service, the search for policy sections and the language model.
- A held action has two traces. The first ends when it is held. The second starts when the gateway settles it, which can be an hour later. The correlation ID joins them.

**Trace IDs in the audit trail.** When a trace is recorded, every audit event the gateway writes has its trace ID in the payload, as `trace_id`. The event's hash covers it, and neither the hash rule nor the table changes. Timelines show it on each step, which is what UC-09 asks for. An event written without a trace is exactly what it was before.

**The gateway starts its own traces.** It ignores a `traceparent` header from its callers, and records every trace whatever the caller asks. OpenTelemetry's default would let an agent name the trace its action is recorded under, or have it left out.

**What a span may hold.** Identifiers and outcomes: the correlation ID, the agent, the tool, the check, the decision and its reason codes, the approval ID, status codes and times. Never an argument, a customer or account number, a key, an exception's message or a query string. The arguments stay in the audit trail, where roles decide who reads them (ADR-022, ADR-023).

**Metrics and logs follow the same path** (US-09.2 to US-09.4). Metrics are pushed to the same collector, and the Grafana dashboard is a JSON file in the repository that the container loads. Logs become one JSON object per line on standard output in every environment, each with its correlation ID and, when there is one, its trace ID, under the same rule about what they may hold.

## Alternatives considered

| Alternative | Outcome |
|---|---|
| A `/metrics` address on each service for Prometheus to read | Rejected. On the public demo it would be one more open address on every service, or one more key to manage. Pushing needs neither. |
| Separate containers for the collector, Prometheus, Tempo, Loki and Grafana | Rejected for this release. Five images and their configuration to keep in step, to show the same screens. The services send standard OpenTelemetry data, so changing the tools later changes no service. |
| A hosted service, such as Grafana Cloud | Rejected. One more account and key, and data about every decision would leave the project. |
| Tracing on the public demo as well | Rejected for this release. There is nowhere on the free tier to keep the traces, so it would slow every request for nothing. |
| A `trace_id` column in `audit.events` | Rejected. It would change the table, the hash rule and every stored event's hash, for a value the payload can hold. |
| Use the correlation ID as the trace ID | Rejected. The agent chooses the correlation ID, a held action has two traces, and a repeated request is a new trace for the same action. |

## Consequences

What we gain:

- One screen shows where an action's time went: each check, each service and each audit write.
- An auditor can go from a timeline's step to its trace, and an operator from a trace to its audit events.
- The latency measurements in US-27 can say which part of a decision is slow.

What it costs:

- Six images gain the OpenTelemetry SDK, its exporter and what they need, about a dozen packages and 10 MB, even where they are not used.
- With a collector set, a decision takes about 6 ms longer (8 ms at p95) and each service uses about 10 MB more memory, measured with the gateway, the bank, the risk engine and OPA on one two-core machine. Without one, nothing changes.
- The Grafana image is large, close to 1 GB to download, and is needed only for the observability screens.
- The API, the SDK and the exporter must share a version, and FastAPI does not yet work with 1.46, so all three stay on 1.45 for now. Dependabot is told so.
- Traces are kept only while the container runs. If the collector is down, or its queue is full, they are lost. A service that is stopped loses the spans of its last few seconds. The audit trail never depends on any of this.
- Trace IDs appear in the audit trail only for actions decided while a collector was set, so not on the public demo.
