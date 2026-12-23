"""Fixtures for tests in every folder of the repository.

``opa_url`` starts a real OPA server with the bank's policies from policies/opa, for
tests that need the bank policy itself (US-02a). It leaves out the token check the
image adds, so those tests send no token. ``opa_with_token`` starts one exactly as
the image does, with OPA_TOKEN set, for the tests of that check (US-11a, ADR-009).
Both need the ``opa`` command. Without it these tests are skipped on a developer's
machine; in CI, where the CI variable is set, they fail instead, so the policy is
never left untested by accident.

``hosted_database`` makes a database owned by an administrator like a hosted
database's own, such as Render's default user (ADR-027): it can create roles but is
not a superuser, so the setup commands are tested the way the public demo runs them.
It needs AUDIT_TEST_DATABASE_URL, as the other PostgreSQL tests do.

``spans`` records traces for one test and ``measured`` its metrics (US-09.1, US-09.2,
ADR-029). Without them nothing is recorded, as in a service with no collector set.
"""

import json
import os
import shutil
import socket
import subprocess
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import httpx2
import pytest

POLICIES = Path(__file__).resolve().parent / "policies" / "opa"
OPA_START_SECONDS = 20
OPA_TEST_TOKEN = "opa-token-for-the-repository-tests-0123456"


@pytest.fixture(scope="session")
def opa_url():
    port = _free_port()
    yield from _serve(
        [
            "run",
            "--server",
            f"--addr=127.0.0.1:{port}",
            "--log-level=error",
            "--bundle",
            "--ignore=*_test.rego",
            str(POLICIES),
        ],
        port,
    )


@pytest.fixture(scope="session")
def opa_with_token():
    """The URL of OPA run with the image's own arguments (its CMD) and OPA_TOKEN, and
    that token."""
    port = _free_port()
    (line,) = [
        line
        for line in (POLICIES / "Dockerfile").read_text(encoding="utf-8").splitlines()
        if line.startswith("CMD ")
    ]
    arguments = [
        f"--addr=127.0.0.1:{port}"
        if argument.startswith("--addr=")
        else str(POLICIES)
        if argument == "/policies"
        else argument
        for argument in json.loads(line.removeprefix("CMD "))
    ]
    for url in _serve(arguments, port, env={"OPA_TOKEN": OPA_TEST_TOKEN}):
        yield url, OPA_TEST_TOKEN


@pytest.fixture
def spans(monkeypatch):
    """Record every span while the test runs; ``spans()`` returns the finished ones."""
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )

    exporter = InMemorySpanExporter()
    provider = TracerProvider(shutdown_on_exit=False)
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    # OpenTelemetry lets a process choose its provider only once; the tests need one
    # that goes away again.
    monkeypatch.setattr(trace, "_TRACER_PROVIDER", provider)
    yield exporter.get_finished_spans
    provider.shutdown()


@pytest.fixture
def measured(monkeypatch):
    """Measure while the test runs. ``measured(name)`` returns the metric's series: each
    set of facts with its value, or with how many times it was timed."""
    from opentelemetry.metrics import _internal
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import InMemoryMetricReader

    reader = InMemoryMetricReader()
    provider = MeterProvider(metric_readers=[reader], shutdown_on_exit=False)
    monkeypatch.setattr(_internal, "_METER_PROVIDER", provider)

    def series(name):
        data = reader.get_metrics_data()
        return {
            frozenset(point.attributes.items()): (
                point.count if hasattr(point, "count") else point.value
            )
            for group in (data.resource_metrics if data else ())
            for scope in group.scope_metrics
            for metric in scope.metrics
            if metric.name == name
            for point in metric.data.data_points
        }

    yield series
    provider.shutdown()


@pytest.fixture
def hosted_database():
    """Make a database whose owner can create roles but is not a superuser and
    cannot create databases, as Render's default user (ADR-027), and return the
    address that connects to it as that owner, as a URL. Each call makes a new database and owner; both are removed
    after the test.

    ``roles`` are the roles the setup creates. One an earlier test made belongs to
    the server's superuser, so the owner is given the ADMIN OPTION on it, which an
    owner that made the role itself has (PostgreSQL 16 and later). ``extensions``
    are enabled first, as Render lets its default user enable pgvector."""
    server = os.environ.get("AUDIT_TEST_DATABASE_URL")
    if not server:
        pytest.skip("set AUDIT_TEST_DATABASE_URL to run the PostgreSQL tests")
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import make_conninfo

    made: list[tuple[str, str]] = []

    def make(roles=(), extensions=()):
        suffix = uuid.uuid4().hex[:12]
        owner, name = f"hosted_owner_{suffix}", f"hosted_test_{suffix}"
        password = f"hosted-owner-password-{suffix}"
        with psycopg.connect(server, autocommit=True) as conn:
            conn.execute(
                sql.SQL(
                    "CREATE ROLE {} WITH LOGIN NOSUPERUSER CREATEROLE NOCREATEDB "
                    "PASSWORD {}"
                ).format(sql.Identifier(owner), sql.Literal(password))
            )
            made.append((owner, name))
            conn.execute(
                sql.SQL("CREATE DATABASE {} OWNER {}").format(
                    sql.Identifier(name), sql.Identifier(owner)
                )
            )
            for role in roles:
                if conn.execute(
                    "SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)
                ).fetchone():
                    conn.execute(
                        sql.SQL(
                            "GRANT {} TO {} WITH ADMIN TRUE, INHERIT FALSE, SET FALSE"
                        ).format(sql.Identifier(role), sql.Identifier(owner))
                    )
        with psycopg.connect(
            make_conninfo(server, dbname=name), autocommit=True
        ) as conn:
            for extension in extensions:
                conn.execute(
                    sql.SQL("CREATE EXTENSION IF NOT EXISTS {}").format(
                        sql.Identifier(extension)
                    )
                )
        address = urlsplit(server)
        host = f"{address.hostname}:{address.port or 5432}"
        return f"postgresql://{owner}:{password}@{host}/{name}"

    yield make
    with psycopg.connect(server, autocommit=True) as conn:
        for owner, name in made:
            conn.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                    sql.Identifier(name)
                )
            )
            conn.execute(
                sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(owner))
            )


def _serve(arguments, port, env=None):
    binary = shutil.which("opa")
    if binary is None:
        message = (
            "the opa command is not installed; see policies/opa/README.md "
            "for how to install it and run the policy tests"
        )
        if os.environ.get("CI"):
            pytest.fail(message)
        pytest.skip(message)

    process = subprocess.Popen(
        [binary, *arguments],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, **(env or {})},
    )
    url = f"http://127.0.0.1:{port}"
    try:
        _wait_until_ready(url, process)
        yield url
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _wait_until_ready(url: str, process: subprocess.Popen) -> None:
    deadline = time.monotonic() + OPA_START_SECONDS
    while time.monotonic() < deadline:
        if process.poll() is not None:
            pytest.fail(f"OPA stopped while starting: {process.stderr.read()}")
        try:
            if httpx2.get(f"{url}/health?bundles=true", timeout=1).status_code == 200:
                return
        except httpx2.HTTPError:
            pass
        time.sleep(0.1)
    pytest.fail(f"OPA did not become ready within {OPA_START_SECONDS} seconds")
