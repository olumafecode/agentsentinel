"""A stopped dependency turns readiness false or is named in it, and the dashboard's
service health panel shows it (US-09.5, UC-12, FR-19).

US-09, criterion 3: given a stopped dependency, when health is checked, then readiness
turns false and the dashboard health tile shows it.

The services run as separate processes (running_services.py), and everything they depend
on is reached through a ``Door``. A shut door is a dependency that has stopped; a stuck
one accepts the connection and never answers. The audit trail is in PostgreSQL, so
these tests need AUDIT_TEST_DATABASE_URL; they are skipped without it.

The gateway is not ready without the audit trail, its record of decisions or the bank
policy, because it can then decide nothing. It names everything else it cannot reach and
stays ready, because it still decides (ADR-018, ADR-019, ADR-020).
"""

import html
import re
import socket
import threading
import time
from contextlib import contextmanager

import httpx2
import pytest
from psycopg.conninfo import conninfo_to_dict

from tests.acceptance.running_services import ADMIN, SERVICES, running, until

NOT_READY = "Not ready"
UNREACHABLE = "Not reachable"
SLEEPING = "No answer yet"


class Door:
    """A TCP address in front of a dependency."""

    def __init__(self, host, port):
        self._behind = (host, port)
        self._flowing = threading.Event()
        self._flowing.set()
        self._open = threading.Event()
        self._connections = set()
        self._listener = None
        self.port = 0
        self.open()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}"

    def open(self):
        self._listener = socket.create_server(("127.0.0.1", self.port))
        # So the thread below notices that the door was shut.
        self._listener.settimeout(0.05)
        self.port = self._listener.getsockname()[1]
        self._open.set()
        self._thread = threading.Thread(target=self._welcome, daemon=True)
        self._thread.start()

    def shut(self):
        self._open.clear()
        self._thread.join()
        self._listener.close()
        self._flowing.set()
        for connection in list(self._connections):
            _hang_up(connection)

    @contextmanager
    def stopped(self):
        self.shut()
        try:
            yield
        finally:
            self.open()

    @contextmanager
    def stuck(self):
        self._flowing.clear()
        try:
            yield
        finally:
            self._flowing.set()

    def _welcome(self):
        while self._open.is_set():
            try:
                caller, _ = self._listener.accept()
            except TimeoutError:
                continue
            caller.settimeout(None)
            threading.Thread(target=self._connect, args=(caller,), daemon=True).start()

    def _connect(self, caller):
        self._connections.add(caller)
        self._flowing.wait()
        try:
            behind = socket.create_connection(self._behind, timeout=5)
        except OSError:
            _hang_up(caller)
            return
        behind.settimeout(None)
        self._connections.add(behind)
        for source, target in ((caller, behind), (behind, caller)):
            threading.Thread(
                target=self._carry, args=(source, target), daemon=True
            ).start()

    def _carry(self, source, target):
        try:
            while data := source.recv(65536):
                self._flowing.wait()
                target.sendall(data)
        except OSError:
            pass
        # A stuck dependency does not close a connection either.
        self._flowing.wait()
        for connection in (source, target):
            _hang_up(connection)
            self._connections.discard(connection)


def _hang_up(connection):
    try:
        connection.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    connection.close()


class Platform:
    """The running services, the doors to what they depend on, and an administrator's
    browser."""

    def __init__(self, services, doors):
        self.services = services
        self.doors = doors
        self.browser = httpx2.Client(
            base_url=services.url("dashboard"), timeout=20, follow_redirects=True
        )

    def sign_in(self):
        page = self.browser.get("/sign-in").text
        (token,) = re.findall(r'name="form_token" value="([^"]+)"', page)
        answer = self.browser.post(
            "/sign-in",
            data={
                "form_token": html.unescape(token),
                "staff_id": ADMIN,
                "password": self.services.keys["STAFF_PASSWORD_" + ADMIN],
            },
        )
        assert answer.url.path == "/approvals", answer.text

    def ready(self, name="gateway"):
        """A service's answer about itself, and how long it took."""
        began = time.monotonic()
        answer = httpx2.get(f"{self.services.url(name)}/readyz", timeout=20)
        return answer.status_code, answer.json(), time.monotonic() - began

    def panel(self, path="/overview", browser=None):
        """The services that stand out on the health panel, with what it says."""
        page = (browser or self.browser).get(path)
        rows = re.findall(
            r"<tr>\s*<td>(.*?)</td>\s*<td>.*?</td>\s*<td>(.*?)</td>",
            page.text.split('id="services-heading"')[1].split("</section>")[0],
            re.DOTALL,
        )
        assert len(rows) == 7, "six services and the audit trail"
        said = {
            html.unescape(name): " ".join(
                html.unescape(re.sub(r"<[^>]+>", " ", text)).split()
            )
            for name, text in rows
        }
        return {name: text for name, text in said.items() if text != "Ready"}


@pytest.fixture(scope="module")
def platform(opa_with_token, module_audit_roles, tmp_path_factory):
    opa_url, opa_token = opa_with_token
    host, port = opa_url.removeprefix("http://").split(":")
    database = conninfo_to_dict(module_audit_roles.gateway)
    doors = {
        "opa": Door(host, int(port)),
        "postgres": Door(database["host"], int(database.get("port", 5432))),
    }

    def through(address):
        parts = conninfo_to_dict(address)
        account = f"{parts['user']}:{parts['password']}"
        port = doors["postgres"].port
        return f"postgresql://{account}@127.0.0.1:{port}/{parts['dbname']}"

    settings = {
        "AUDIT_DATABASE_URL": through(module_audit_roles.gateway),
        "AUDIT_READER_DATABASE_URL": through(module_audit_roles.reader),
    }
    output = tmp_path_factory.mktemp("stopped")
    with running(
        (doors["opa"].url, opa_token), "", output, *SERVICES, **settings
    ) as services:
        for name, setting in (
            ("demo-bank", "BANK_URL"),
            ("risk-engine", "RISK_ENGINE_URL"),
            ("rag-service", "RAG_SERVICE_URL"),
            ("approval-service", "APPROVAL_SERVICE_URL"),
        ):
            doors[name] = Door("127.0.0.1", services.ports[name])
            services.environment[setting] = doors[name].url
        # Again, now that the others are behind doors.
        services.restart("gateway")
        services.start("dashboard")
        platform = Platform(services, doors)
        platform.sign_in()
        yield platform
        platform.browser.close()


@pytest.fixture(autouse=True)
def _everything_is_back(platform):
    yield
    # The gateway and the dashboard connect to a database that is back in their own time.
    until(platform.panel, lambda said: said == {})


def quickest(answers):
    """The least time one of the answers took. A gateway that waits for what does not
    answer is slow every time; a busy machine is slow only now and then."""
    return min(seconds for _, _, seconds in answers)


def test_with_everything_running_all_is_ready(platform):
    status, body, _ = platform.ready()

    assert (status, body["status"]) == (200, "ready")
    assert "unavailable" not in body.values()
    assert platform.ready("dashboard")[0] == 200
    assert platform.panel() == {}


def test_without_the_bank_policy_the_gateway_is_not_ready(platform):
    with platform.doors["opa"].stopped():
        status, body, _ = platform.ready()
        panel = platform.panel()

    assert (status, body["status"], body["policy"]) == (503, "not_ready", "unavailable")
    assert panel == {
        "Gateway": f"{NOT_READY} It cannot reach the bank policy.",
        "Bank policy (OPA)": f"{UNREACHABLE} It could not be reached.",
    }


def test_without_the_database_the_gateway_says_so_before_a_probe_gives_up(platform):
    with platform.doors["postgres"].stopped():
        answers = [platform.ready() for _ in range(3)]
        panel = platform.panel()

    for status, body, _ in answers:
        assert (status, body["audit"], body["decisions"]) == (
            503,
            "unavailable",
            "unavailable",
        )
        assert body["policy"] == "ready"
    assert quickest(answers) < 2
    assert panel == {
        "Gateway": (
            f"{NOT_READY} It cannot reach the audit trail or its record of decisions."
        ),
        "Audit trail (PostgreSQL)": f"{NOT_READY} It could not be read.",
    }


@pytest.mark.parametrize(
    ("name", "field", "tile", "called"),
    [
        ("demo-bank", "bank", "Demo bank", "the demo bank"),
        ("risk-engine", "risk", "Risk engine", "the risk engine"),
        (
            "rag-service",
            "explanations",
            "Explanation service",
            "the explanation service",
        ),
    ],
)
def test_the_gateway_names_a_helper_that_stopped_and_stays_ready(
    platform, name, field, tile, called
):
    with platform.doors[name].stopped():
        status, body, _ = platform.ready()
        panel = platform.panel()

    assert (status, body["status"], body[field]) == (200, "ready", "unavailable")
    assert panel == {
        "Gateway": f"Ready It cannot reach {called}.",
        tile: f"{UNREACHABLE} It could not be reached.",
    }


def test_without_the_approval_service_the_panel_is_still_shown(platform):
    """Nobody can be signed in then, so the overview itself cannot be opened."""
    with (
        platform.doors["approval-service"].stopped(),
        httpx2.Client(base_url=platform.services.url("dashboard")) as visitor,
    ):
        gateway, body, _ = platform.ready()
        dashboard, _, _ = platform.ready("dashboard")
        page = platform.browser.get("/overview")
        panel = platform.panel()
        signed_out = visitor.get("/overview")

    assert (gateway, body["approvals"]) == (200, "unavailable")
    assert dashboard == 503
    assert page.status_code == 503
    assert "The approval service is not available" in page.text
    assert panel == {
        "Gateway": "Ready It cannot reach the approval service.",
        "Approval service": f"{UNREACHABLE} It could not be reached.",
    }
    assert (signed_out.status_code, signed_out.headers["location"]) == (303, "/sign-in")


def test_dependencies_that_never_answer_do_not_hold_up_the_gateway(platform):
    """As when a computer sleeps or a network drops what it is sent."""
    doors = platform.doors
    with doors["opa"].stuck(), doors["demo-bank"].stuck():
        with doors["postgres"].stuck():
            answers = [platform.ready() for _ in range(3)]
        panel = platform.panel()

    assert quickest(answers) < 2
    for status, body, _ in answers:
        assert status == 503
        assert {name for name, said in body.items() if said == "unavailable"} == {
            "audit",
            "decisions",
            "policy",
            "bank",
        }
    assert panel["Gateway"].startswith(f"{NOT_READY} It cannot reach the bank policy")
    assert panel["Bank policy (OPA)"].startswith(SLEEPING)
    assert panel["Demo bank"].startswith(SLEEPING)


def test_the_log_says_when_a_dependency_stopped_and_when_it_was_back(platform):
    def about_policy():
        return [
            line["message"]
            for line in platform.services.logged()["gateway"]
            if line["message"].startswith("the bank policy ")
        ]

    platform.ready()
    before = len(about_policy())
    with platform.doors["opa"].stopped():
        platform.ready()
        platform.ready()
    until(lambda: platform.ready()[0], lambda status: status == 200)

    assert about_policy()[before:] == [
        "the bank policy is not ready",
        "the bank policy is ready again",
    ]
