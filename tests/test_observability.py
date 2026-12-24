"""observability/check.py asks Grafana for every panel's data (US-09.3, ADR-029).

Here a stand-in answers as Grafana's data sources do. That the dashboard's queries name
what the services send is checked in tests/acceptance/test_metrics.py.
"""

import importlib.util
import json
import re
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "observability_check", ROOT / "observability" / "check.py"
)
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


@contextmanager
def grafana(answers, *, status=200):
    """A Grafana whose Prometheus gives each query the values ``answers(query)``
    returns, oldest first, or no line at all for None."""
    asked = set()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            address = urlsplit(self.path)
            source = address.path.split("/uid/")[1]
            asked.add(source)
            if source == "tempo/api/search":
                answer = {"traces": [{}, {}]}
            elif source.startswith("loki/"):
                answer = {"data": {"result": [{"values": [["1", "a"], ["2", "b"]]}]}}
            else:
                values = answers(parse_qs(address.query)["query"][0])
                line = {"metric": {"decision": "ALLOW", "job": "gateway"}}
                if source.endswith("/query_range"):
                    line["values"] = [
                        [at, value] for at, value in enumerate(values or [])
                    ]
                elif values:
                    line["value"] = [0, values[-1]]
                answer = {"data": {"result": [line] if values else []}}
            body = json.dumps(answer).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", asked
    finally:
        server.shutdown()


def run(url, capsys):
    """The exit code, each panel's line by its title, and all that was printed."""
    code = check.main(["--grafana", url, "--wait", "0"])
    printed = capsys.readouterr()
    rows = dict(
        re.split(r"\s{2,}", line, maxsplit=1)
        for line in printed.out.splitlines()
        if "  " in line
    )
    return code, rows, printed.out + printed.err


def test_it_passes_when_every_panel_has_data(capsys):
    with grafana(lambda query: ["3", "NaN", "7", "2"]) as (url, asked):
        code, rows, printed = run(url, capsys)

    assert code == 0
    assert "All 24 panels have their data." in printed
    assert rows["Decisions over time, by outcome"] == "ALLOW 7", "a chart's highest"
    assert rows["Decision time, p95"] == "ALLOW gateway 2", "a number's latest"
    assert rows["Recent actions"] == "2 actions"
    assert rows["What the services logged"] == "2 lines"
    assert asked == {
        "prometheus/api/v1/query",
        "prometheus/api/v1/query_range",
        "tempo/api/search",
        "loki/loki/api/v1/query_range",
    }


@pytest.mark.parametrize("nothing", [None, ["NaN"]], ids=["no line", "no number"])
def test_it_fails_and_names_the_panel_without_data(capsys, nothing):
    def answers(query):
        return nothing if "agentsentinel_check_duration" in query else ["7"]

    with grafana(answers) as (url, _):
        code, rows, printed = run(url, capsys)

    assert code == 1
    assert rows["Check time, p95, by check"] == "NO DATA"
    assert "1 of 24 panels have no data" in printed


def test_a_panel_that_shows_only_trouble_may_be_empty(capsys):
    def answers(query):
        return (
            None
            if query.endswith('> 0, "service", "$1", "job", "agentsentinel/(.*)")')
            else ["7"]
        )

    with grafana(answers) as (url, _):
        code, rows, _ = run(url, capsys)

    assert code == 0
    assert rows["Errors over time, by service"] == "no errors"
    assert rows["Refused requests over time"] == "none refused"


def test_it_says_so_when_grafana_cannot_answer(capsys):
    with grafana(lambda query: ["7"], status=502) as (url, _):
        code, _, printed = run(url, capsys)
    assert code == 2
    assert "HTTP 502 from prometheus" in printed

    code, _, printed = run("http://127.0.0.1:1", capsys)
    assert code == 2
    assert "Is the stack running with Grafana?" in printed


def test_a_count_does_not_start_again_after_a_gap_in_the_measurements():
    """While a computer sleeps nothing is measured. A minute after it wakes, "the value
    a minute ago" is missing, and a query that then assumes 0 counts everything again."""
    panels = json.loads(check.DASHBOARD.read_text(encoding="utf-8"))["panels"]
    queries = [
        target["expr"]
        for panel in panels
        for target in panel.get("targets", [])
        if " offset " in target.get("expr", "")
    ]

    assert len(queries) > 10
    for query in queries:
        looks_back = re.findall(r"\w+(?:\{[^}]*\})? offset (\S+) or (\w+)", query)
        assert looks_back, query
        assert {then for _, then in looks_back} == {"last_over_time"}, query


def test_a_service_has_one_color_everywhere_and_no_other_service_has_it():
    """Grafana's own palette gave the gateway and the risk engine the same red."""
    panels = json.loads(check.DASHBOARD.read_text(encoding="utf-8"))["panels"]
    charts = [
        panel
        for panel in panels
        if panel["title"].endswith("by service") or panel["title"].startswith("Calls")
    ]
    colors = {}
    for panel in charts:
        for override in panel["fieldConfig"]["overrides"]:
            (color,) = override["properties"]
            service = override["matcher"]["options"]
            colors.setdefault(service, set()).add(color["value"]["fixedColor"])

    assert len(charts) == 7
    assert set(colors) == {
        *("gateway", "risk-engine", "approval-service", "rag-service"),
        *("demo-bank", "dashboard", "opa"),
    }
    assert all(len(found) == 1 for found in colors.values())
    assert len(set.union(*colors.values())) == len(colors)
