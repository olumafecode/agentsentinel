"""Fixtures for tests in every folder of the repository.

``opa_url`` starts a real OPA server with the bank's policies from policies/opa, for
tests that need the bank policy itself (US-02a). It leaves out the token check the
image adds, so those tests send no token. ``opa_with_token`` starts one exactly as
the image does, with OPA_TOKEN set, for the tests of that check (US-11a, ADR-009).
Both need the ``opa`` command. Without it these tests are skipped on a developer's
machine; in CI, where the CI variable is set, they fail instead, so the policy is
never left untested by accident.
"""

import json
import os
import shutil
import socket
import subprocess
import time
from pathlib import Path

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
