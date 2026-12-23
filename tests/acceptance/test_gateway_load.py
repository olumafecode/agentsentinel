"""The load that makes the gateway's autoscaler act (US-23b.2): k8s/load/load.py.

The Job in k8s/load sends many copies of one request. These tests run the script over
HTTP against the real gateway, OPA and risk engine, and check what the Kubernetes test
relies on: every copy is answered, and only the first request is decided, run and
audited. The autoscaler itself is tested on the cluster (py k8s/cluster.py scale).
"""

import importlib.util
import json
import threading
import time
from collections import Counter
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import uvicorn

from banking_agent.config import VeraSettings
from sentinel_audit.store import AuditStore
from sentinel_gateway.main import REPLAY_HEADER

SCRIPT = Path(__file__).resolve().parents[2] / "k8s" / "load" / "load.py"

spec = importlib.util.spec_from_file_location("gateway_load", SCRIPT)
load = importlib.util.module_from_spec(spec)
spec.loader.exec_module(load)


@contextmanager
def served(app):
    """The app on a free port of this machine, as uvicorn serves it in its image."""
    server = uvicorn.Server(
        uvicorn.Config(app, port=0, access_log=False, log_config=None)
    )
    thread = threading.Thread(target=server.run)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started:
            assert time.monotonic() < deadline, "the gateway did not start"
            time.sleep(0.02)
        port = server.servers[0].sockets[0].getsockname()[1]
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)


@contextmanager
def answering(*statuses, replayed=True):
    """A server that gives these statuses in turn, the last one for good. Yields its
    address and the port each request came from."""
    ports = []
    left = list(statuses)
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            with lock:
                ports.append(self.client_address[1])
                status = left.pop(0) if len(left) > 1 else left[0]
            self.send_response(status)
            if replayed:
                self.send_header(load.REPLAY_HEADER, "true")
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", ports
    finally:
        server.shutdown()
        server.server_close()


def send_for(url, seconds):
    return load.send_copies(url, b"{}", {}, time.monotonic() + seconds)


def run_against(stack, url, **kwargs):
    settings = VeraSettings(gateway_url=url, agent_key=stack.agent_key)
    return load.run(settings, stack.session_key, seconds=1, workers=4, **kwargs)


def check_one_decision(result, events):
    assert result["decision"] == "ALLOW"
    assert set(result["answers"]) == {load.ANSWERED}
    assert result["answers"][load.ANSWERED] > 10
    assert Counter(event.event_type for event in events) == {
        "action_received": 1,
        "decision_made": 1,
        "action_executed": 1,
    }


def test_every_copy_is_answered_but_only_the_first_request_is_decided(stack):
    with served(stack.gateway.app) as url:
        result = run_against(stack, url)

    check_one_decision(result, stack.audit.for_correlation(result["correlation_id"]))


def test_the_same_holds_with_the_record_and_the_audit_trail_in_postgresql(
    make_stack, audit_database
):
    store = AuditStore.connect(audit_database, wait=True)
    try:
        stack = make_stack(audit=store)
        with served(stack.gateway.app) as url:
            result = run_against(stack, url)
            # Read before the gateway stops, because it closes the pool.
            events = list(store.events())
    finally:
        store.close()

    check_one_decision(result, events)


def test_the_script_knows_the_gateways_own_replay_header():
    assert load.REPLAY_HEADER == REPLAY_HEADER


def test_each_thread_opens_a_new_connection_so_added_replicas_get_a_share(monkeypatch):
    monkeypatch.setattr(load, "REQUESTS_PER_CONNECTION", 5)
    with answering(200) as (url, ports):
        seen = send_for(url, 0.5)

    by_connection = Counter(ports)
    assert seen == {load.ANSWERED: len(ports)}
    assert len(by_connection) > 1
    assert max(by_connection.values()) == 5


def test_every_other_answer_is_counted_by_what_it_was():
    with answering(503, 401, 200) as (url, _):
        seen = send_for(url, 1)

    assert seen["HTTP 503"] == 1
    assert seen["HTTP 401"] == 1
    assert seen[load.ANSWERED] > 0


def test_a_copy_that_was_decided_again_is_told_apart():
    with answering(200, replayed=False) as (url, _):
        seen = send_for(url, 0.2)

    assert set(seen) == {load.AGAIN}


def test_a_gateway_that_does_not_answer_is_tried_again():
    with answering(200) as (url, _):
        pass

    assert set(send_for(url, 0.5)) == {load.NO_ANSWER}


@pytest.mark.parametrize(
    ("answers", "code"),
    [
        ({load.ANSWERED: 9000}, 0),
        ({load.ANSWERED: 9000, load.NO_ANSWER: 2}, 0),
        ({load.ANSWERED: 9000, load.AGAIN: 1}, 1),
        ({"HTTP 401": 700}, 1),
    ],
)
def test_the_job_fails_when_a_copy_is_decided_again_or_none_is_answered(
    monkeypatch, capsys, answers, code
):
    monkeypatch.setenv("VERA_AGENT_KEY", "a-key")
    monkeypatch.setenv("SESSION_TOKEN_KEY", "k" * 32)
    monkeypatch.setattr(load, "run", lambda settings, key: {"answers": answers})

    assert load.main() == code
    assert json.loads(capsys.readouterr().out) == {"answers": answers}


def test_the_load_ends_before_its_job_is_stopped():
    job = (SCRIPT.parent / "gateway-load.yaml").read_text(encoding="utf-8")

    assert "activeDeadlineSeconds: 300" in job
    assert load.SECONDS + 60 <= 300
