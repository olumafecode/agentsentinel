# Sentinel telemetry

Traces for every AgentSentinel service. A trace shows one request's path through the services as steps: what each did, how long it took and how it ended.

| | |
|---|---|
| First built in | Sprint 3 |
| Story | US-09 (US-09.1, traces with correlation IDs) |
| Requirements | FR-19; NFR-11 |
| Decision record | [ADR-029](../../docs/adr/ADR-029-observability.md) |

The gateway, the demo bank, the risk engine, the explanation service, the approval service and the dashboard use it. They record traces only when `OTEL_EXPORTER_OTLP_ENDPOINT` names an OpenTelemetry collector, which `docker-compose.observability.yml` sets. Everywhere else every function here does nothing.

## What is in it

| Module | Contents |
|---|---|
| `sentinel_telemetry` | `start` (the settings a service gives FastAPI), `span` (a step inside a request), `note` (facts about the current step) and `trace_id` |
| `sentinel_telemetry.outgoing` | `traced_client`, an `httpx2` client whose calls are steps of the trace and carry it to the next service |
| `sentinel_telemetry.export` | Sending the steps to the collector in batches, from a background thread. Loaded only when a collector is set |

## See an action's trace

From the repository root, in PowerShell:

```
$env:COMPOSE_FILE = "docker-compose.yml;docker-compose.observability.yml"
docker compose up --build --wait
docker compose run --rm --build vera
```

The first start downloads the Grafana image, close to 1 GB. Vera's output ends each action's line with its correlation ID in square brackets. To find its trace:

1. Open http://localhost:3000/explore and choose **Tempo** at the top.
2. Choose **TraceQL**, paste this with the correlation ID in it, and run it:

   ```
   { span.agentsentinel.correlation_id = "00000000-0000-4000-8000-000000000000" }
   ```

3. Open the trace. A held action has two: one until it was held, and one from when staff had decided.

It works the other way too. The dashboard's timeline for the action (http://localhost:8005, **Timelines**) shows the trace ID on every step. In Grafana, choose **Trace ID** instead of **TraceQL** and paste it to open the trace.

The duration in the list covers the whole trace, including the explanation, which is written after the gateway has answered. To see how long the answer took, open the trace and read its first step, `POST /v1/actions/evaluate`.

The traces are gone once the container is removed. To go back to the stack without Grafana, run `docker compose down` and open a new terminal.

## Add a step

```python
from sentinel_telemetry import note, span

with span("search policy sections"):
    found = search(query)
    note(sections=len(found))
```

Facts are stored as `agentsentinel.<name>`. Give identifiers and outcomes only, never an argument, a customer or account number, a key, or free text: anyone who can open Grafana can read them. When the work raises an exception, the step records its type and not its message.

Two kinds of request are never traced: health checks, and the paths a service names as `quiet`, such as the one the gateway asks every two seconds for new approvals.

## Tests

From the repository root:

```
py -m pytest -q libs/sentinel-telemetry
```

`tests/acceptance/test_tracing.py` starts the real services as separate processes with a stand-in collector and follows allowed, blocked and held actions through them. It needs the `opa` command (see `policies/opa/README.md`), as CI has.
