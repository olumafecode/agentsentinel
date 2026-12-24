# Observability

Grafana for the local stack: a dashboard of what AgentSentinel is doing, with the trace of every action and what the services logged.

| | |
|---|---|
| First built in | Sprint 3 |
| Story | US-09 (US-09.3, the Grafana dashboard; US-09.4, the logs on it) |
| Requirements | FR-15, FR-19; NFR-02, NFR-11 |
| Decision record | [ADR-029](../docs/adr/ADR-029-observability.md) |

| File | What it is |
|---|---|
| `grafana/agentsentinel-operations.json` | The dashboard, "AgentSentinel operations" |
| `grafana/provisioning.yaml` | Tells Grafana to load it |
| `check.py` | Checks that every panel has its data |

The services measure themselves with `libs/sentinel-telemetry` and send it to the `observability` service in `docker-compose.observability.yml`. The public demo and the Kubernetes profile measure nothing; their services write the same log lines to standard output.

## Open the dashboard

From the repository root, in PowerShell:

```
$env:COMPOSE_FILE = "docker-compose.yml;docker-compose.observability.yml"
docker compose down -v
docker compose up --build --wait
docker compose run --rm --build vera
py observability/check.py
```

Then open http://localhost:3000. Grafana opens on the dashboard and asks for no sign-in. `down -v` deletes the local database first, because Vera's scenarios expect a fresh one.

`check.py` reads the dashboard's own queries, asks Grafana for each, and prints what each panel shows. It exits with 1 if a panel that should have data has none.

The dashboard shows the last 30 minutes. When no agent has asked for anything in that time, the counts are 0 and the times say "No traffic", while CPU and memory still move. Run Vera again, or choose a longer time range at the top right. The bars and totals are exact for any range; the line charts can miss a short burst when the range is longer than a few hours.

## What it shows

| Row | Panels |
|---|---|
| At the top | Requests per second, error rate, decision time at p95 against the 300 ms target (NFR-02), decisions, the busiest service's CPU, incidents |
| Decisions | By outcome over time and in total, why actions were held or stopped, and where each explanation's words came from |
| Traffic, errors and latency | Requests, errors (HTTP 5xx) and request time at p95 for each service |
| Where a decision's time goes | Decision time at p50 and p95, and the time of each check and each call to another service |
| Saturation | CPU, memory and requests in progress for each service |
| Security events | Incidents by severity, quarantines and releases, and refused requests |
| Recent actions | The newest actions. Open a trace ID to see every step |
| Logs | Every line the services logged, newest first |

A blocked action is not an error. It is answered with HTTP 200 and counted as a decision.

Counts are exact: each query subtracts the value a counter had before, and a total adds those differences up. When the computer has slept in between, that is the last value measured before it did, so nothing is counted twice; what came before a service was restarted is still counted. Prometheus's own `rate` and `increase` would miss the first event of a new counter and round between measurements, which shows when a demonstration has only a few actions.

## Follow one action

1. Copy the action's correlation ID: Vera prints it in square brackets, and the security dashboard shows it on the action's timeline.
2. Paste it into **Correlation ID** at the top of the page and press Enter. The last panel then shows only what the services logged about that action.
3. Open a line to see its facts, and choose its **Trace** link to see the trace it was written in.

Empty the box to see every line again. The trace ID is also on each step of the timeline on the security dashboard, so the logs, the traces and the audit trail lead to one another.

## Change the dashboard

Changes made in the browser are not kept. Edit a panel there, choose **Export** and copy the JSON over `grafana/agentsentinel-operations.json`, keeping its `uid` and title. `tests/acceptance/test_metrics.py` fails when a query names a metric or a fact that no service sends.

## Tests

```
py -m pytest -q tests/test_observability.py tests/test_compose_settings.py
```

`tests/acceptance/test_metrics.py` runs the real services and needs the `opa` command, as CI has.
