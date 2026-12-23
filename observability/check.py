"""Check that every panel of the Grafana dashboard has its data (US-09.3, ADR-029).

    py observability/check.py

Start the stack with docker-compose.observability.yml and run Vera's scenarios first
(libs/sentinel-telemetry/README.md). This reads the dashboard's own queries from
grafana/agentsentinel-operations.json and asks Grafana's Prometheus, Tempo and Loki for
each, so it finds a metric that was renamed or is no longer sent. It waits up to a minute for
new data to arrive, prints what each panel shows, and exits with 1 if one that should
have data has none. For a chart it prints each line's highest value. It needs only
Python.
"""

import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Sequence
from pathlib import Path
from typing import Any

DASHBOARD = (
    Path(__file__).resolve().parent / "grafana" / "agentsentinel-operations.json"
)
GRAFANA = "http://localhost:3000"
RANGE_SECONDS = 1800
"""The dashboard opens on the last 30 minutes."""
STEP_SECONDS = 10
BAR_SECONDS = 60
SENT_EVERY_SECONDS = 10
"""OTEL_METRIC_EXPORT_INTERVAL in docker-compose.observability.yml."""
WAIT_SECONDS = 60
MOST_LINES = 1000
EMPTY_IS_FINE = {
    "Errors over time, by service": "no errors",
    "Refused requests over time": "none refused",
}
"""Panels that have data only when something went wrong."""


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check the dashboard's data.")
    parser.add_argument("--grafana", default=GRAFANA, help=f"default: {GRAFANA}")
    parser.add_argument(
        "--wait", type=float, default=WAIT_SECONDS, help="seconds to wait for data"
    )
    args = parser.parse_args(argv)
    panels = [
        panel
        for panel in json.loads(DASHBOARD.read_text(encoding="utf-8"))["panels"]
        if panel["type"] != "row"
    ]
    print("Waiting for the services' latest measurements ...", file=sys.stderr)
    deadline = time.monotonic() + args.wait
    try:
        while True:
            time.sleep(min(SENT_EVERY_SECONDS, args.wait))
            shown = {panel["title"]: ask(args.grafana, panel) for panel in panels}
            if not missing(shown) or time.monotonic() >= deadline:
                break
    except (OSError, ValueError) as exc:
        print(f"Grafana could not answer at {args.grafana}: {exc}", file=sys.stderr)
        print("Is the stack running with Grafana? See the top of this file.")
        return 2

    width = max(map(len, shown))
    for title, found in shown.items():
        print(f"{title:<{width}}  {found or EMPTY_IS_FINE.get(title, 'NO DATA')}")
    empty = missing(shown)
    if empty:
        print(
            f"\n{len(empty)} of {len(shown)} panels have no data for the last 30 minutes."
        )
        print("Run Vera's scenarios, then this again.")
        return 1
    print(f"\nAll {len(shown)} panels have their data.")
    return 0


def missing(shown: dict[str, str]) -> list[str]:
    return [t for t, found in shown.items() if not found and t not in EMPTY_IS_FINE]


def ask(grafana: str, panel: dict[str, Any]) -> str:
    """What a panel shows, in short, or nothing if it has no data."""
    if panel["datasource"]["type"] == "tempo":
        return _traces(grafana, panel["targets"][0]["query"])
    if panel["datasource"]["type"] == "loki":
        return _lines(grafana, panel["targets"][0]["expr"])
    highest = panel["type"] == "timeseries"
    lines = (_series(grafana, target, highest=highest) for target in panel["targets"])
    return "; ".join(filter(None, lines))


def _series(grafana: str, target: dict[str, Any], *, highest: bool) -> str:
    """Each line's latest value, or its highest over the time shown."""
    query = target["expr"].replace("$__range", f"{RANGE_SECONDS}s")
    query = query.replace("$__interval", f"{BAR_SECONDS}s")
    if target["instant"]:
        answer = _get(grafana, "prometheus", "api/v1/query", query=query)
    else:
        now = int(time.time())
        answer = _get(
            grafana,
            "prometheus",
            "api/v1/query_range",
            query=query,
            start=now - RANGE_SECONDS,
            end=now,
            step=STEP_SECONDS,
        )
    found = []
    for series in answer["data"]["result"]:
        samples = series["values"] if "values" in series else [series["value"]]
        values = [float(text) for _, text in samples if text != "NaN"]
        if not values:
            continue
        value = max(values) if highest else values[-1]
        facts = series["metric"]
        # The panel names a line by its legend, such as {{decision}}.
        name = target["legendFormat"] or " ".join(facts.values())
        for fact, text in facts.items():
            name = name.replace("{{" + fact + "}}", text)
        found.append(f"{name} {value:.3g}".strip())
    return ", ".join(found[:6]) + (", ..." if len(found) > 6 else "")


def _traces(grafana: str, query: str) -> str:
    now = int(time.time())
    answer = _get(
        grafana, "tempo", "api/search", q=query, start=now - RANGE_SECONDS, end=now
    )
    count = len(answer.get("traces") or [])
    return f"{count} actions" if count else ""


def _lines(grafana: str, query: str) -> str:
    """How many lines there are when the correlation ID box is empty."""
    now = time.time_ns()
    answer = _get(
        grafana,
        "loki",
        "loki/api/v1/query_range",
        query=query.replace("$correlation_id", ""),
        start=now - RANGE_SECONDS * 10**9,
        end=now,
        limit=MOST_LINES,
    )
    count = sum(len(stream["values"]) for stream in answer["data"]["result"])
    return f"{count}{' or more' if count == MOST_LINES else ''} lines" if count else ""


def _get(grafana: str, source: str, path: str, **parameters: Any) -> dict[str, Any]:
    """Ask one of Grafana's data sources, through Grafana."""
    address = f"{grafana.rstrip('/')}/api/datasources/proxy/uid/{source}/{path}"
    url = f"{address}?{urllib.parse.urlencode(parameters)}"
    try:
        with urllib.request.urlopen(url, timeout=15) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        reason = exc.read().decode("utf-8", "replace")[:300]
        raise OSError(f"HTTP {exc.code} from {source}: {reason}") from exc


if __name__ == "__main__":
    sys.exit(main())
