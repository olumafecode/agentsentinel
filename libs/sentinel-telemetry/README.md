# Sentinel telemetry

Logs, traces and metrics for every AgentSentinel service. A log line says that something happened. A trace shows one request's path through the services as steps: what each did, how long it took and how it ended. Metrics count and time what all requests do.

| | |
|---|---|
| First built in | Sprint 3 |
| Story | US-09 (US-09.1, traces with correlation IDs; US-09.2, metrics; US-09.4, JSON logs; US-09.5, readiness) |
| Requirements | FR-19; NFR-11 |
| Decision record | [ADR-029](../../docs/adr/ADR-029-observability.md) |

The gateway, the demo bank, the risk engine, the explanation service, the approval service and the dashboard use it. They write their log lines everywhere. They record traces and metrics, and send a copy of the lines, only when `OTEL_EXPORTER_OTLP_ENDPOINT` names an OpenTelemetry collector, which `docker-compose.observability.yml` sets.

## What is in it

| Module | Contents |
|---|---|
| `sentinel_telemetry` | `start` (sets everything up and returns the settings a service gives FastAPI). For logs and traces: `about` (which action the work is about). For traces: `span` (a step inside a request), `note` (facts about the current step) and `trace_id`. For metrics: `count`, `observe` and `timed` |
| `sentinel_telemetry.logs` | The format of a log line, and what is taken out of it |
| `sentinel_telemetry.metrics` | The counters and times, and `watch_process`, which reports a service's CPU time and memory |
| `sentinel_telemetry.outgoing` | `traced_client`, an `httpx2` client whose calls are steps of the trace, carry it to the next service and are timed |
| `sentinel_telemetry.readiness` | `Dependency` and `all_ready`: asking what a service depends on whether it is ready |
| `sentinel_telemetry.export` | Sending the steps, the metrics and the log lines to the collector, from background threads. Loaded only when a collector is set |

## Read the log lines

Every service writes one JSON object per line to standard output, so `docker compose logs`, `kubectl logs` and Render's log page all show the same lines. A real one, spread out here:

```json
{
  "time": "2026-12-23T18:54:39.174Z",
  "level": "INFO",
  "service": "gateway",
  "message": "BLOCK issue_refund for 65c2e724-f324-49fb-b4d5-e7b387761bf8 (agent AGT-001): HIGH_RISK",
  "correlation_id": "65c2e724-f324-49fb-b4d5-e7b387761bf8",
  "logger": "sentinel_gateway",
  "trace_id": "de55be0d876700f0dfd1745ff6bc3823"
}
```

| Field | When |
|---|---|
| `time` (UTC), `level`, `service`, `message`, `logger` | Always |
| `correlation_id` | When the service knows which action the line is about |
| `trace_id` | When a collector is set, on every line written while answering a request or settling a held action |
| `method`, `path`, `status` | On the line of each request |
| `error`, `stack` | When something failed: the exception's type with its causes, and where it happened |

To see what every service logged about one action, in PowerShell:

```
docker compose logs --no-log-prefix | Select-String "65c2e724-f324-49fb-b4d5-e7b387761bf8"
```

With Grafana running, paste the correlation ID into the box at the top of the dashboard instead (`observability/README.md`).

**What a line never holds.** An exception's message is replaced by its type, customer, account, transaction and dispute numbers become `CUS-***`, and a request's query string and caller's address are left out. This is done here, for every line, whatever a message says. The rest is up to the message: log identifiers and outcomes, never an argument or what somebody wrote.

Health checks, and the paths a service names as `quiet`, have a line only when they fail. Other packages, apart from the web server, are heard only when something is wrong. A service that cannot start, for example because a setting is missing, says why with the exception's text, as Python prints it: no customer is involved yet, and the text says what to fix.

Without `AUDIT_DATABASE_URL` the gateway also prints its audit records there, for local runs. Those start with `{"correlation_id"` and log lines with `{"time"`.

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

It works the other way too. The dashboard's timeline for the action (http://localhost:8005, **Timelines**) shows the trace ID on every step. In Grafana, choose **Trace ID** instead of **TraceQL** and paste it to open the trace. The log lines have it too, as `trace_id`.

The duration in the list covers the whole trace, including the explanation, which is written after the gateway has answered. To see how long the answer took, open the trace and read its first step, `POST /v1/actions/evaluate`.

The traces are gone once the container is removed. To go back to the stack without Grafana, run `docker compose down` and open a new terminal.

## Name the action

```python
from sentinel_telemetry import about

about(request.correlation_id)
log.info("ran %s", tool_name)
```

`about` puts the correlation ID on every line from there on, and on the current step of the trace. It lasts for the rest of the request. A loop that handles several actions gives each its own `contextvars.copy_context().run(...)`, as `sentinel_gateway/settlement.py` does, so one action's ID does not end up on the next one's lines.

## Add a step

```python
from sentinel_telemetry import note, span

with span("search policy sections"):
    found = search(query)
    note(sections=len(found))
```

Facts are stored as `agentsentinel.<name>`. Give identifiers and outcomes only, never an argument, a customer or account number, a key, or free text: anyone who can open Grafana can read them. When the work raises an exception, the step records its type and not its message.

Two kinds of request are never traced or measured, and are logged only when they fail: health checks, and the paths a service names as `quiet`, such as the one the gateway asks every two seconds for new approvals.

## Add a measure

```python
from sentinel_telemetry import count, timed

with timed("agentsentinel.check.duration", check="bank_policy"):
    decide()
count("agentsentinel.decisions", decision="ALLOW")
```

Prometheus shows them as `agentsentinel_check_duration_seconds` and `agentsentinel_decisions_total`. Every different set of facts is a series it keeps, so give only facts with a short, fixed list of values, never an ID, an amount or a name the caller chose. FastAPI already measures each request, and `traced_client` each call to another service. What the gateway counts is in `services/sentinel-gateway/src/sentinel_gateway/measures.py`, and the Grafana dashboard in `observability/`.

## Say what is missing

A service that depends on others names each one and how to ask it, and asks them all at once when it is asked whether it is ready itself:

```python
from sentinel_telemetry.readiness import Dependency, all_ready

policy = Dependency("the bank policy", opa.ready)
trail = Dependency("the audit trail", store.ready)

policy_ready, trail_ready = all_ready([policy, trail])
```

The answer comes within a second and a half, whatever happens to the others: Compose waits two seconds for it, and Kubernetes and the dashboard's health panel three. One that has not answered by then is not ready. Asked one after another, two questions to a stopped database would take four seconds, and the service would look stopped itself instead of saying what is missing.

Each change is logged once: `the bank policy is not ready`, then `the bank policy is ready again`.

## Tests

From the repository root:

```
py -m pytest -q libs/sentinel-telemetry
```

`tests/acceptance/test_logs.py`, `test_tracing.py` and `test_metrics.py` run the real services as separate processes with a stand-in collector. They follow allowed, blocked and held actions through them, check that an action's lines, trace and audit events name each other, and compare what is counted with what Vera did. `test_stopped_dependency.py` stops, and freezes, what the services depend on. They need the `opa` command (see `policies/opa/README.md`), as CI has.
