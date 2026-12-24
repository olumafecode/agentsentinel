"""The service health panel (US-22.3, US-09.5, ADR-009).

It is on the overview, and on the page that says the approval service is not available:
without that service nobody can be signed in, so the overview cannot be opened just when
the panel is needed. Opening either asks every service whether it is ready, all at once,
and the panel shows what each answered and how long it took. On Render's free tier a service
sleeps after 15 minutes without traffic and wakes on the next request, which takes up
to a minute; the panel's request is that next request, so opening the overview wakes
every service. A service that has not answered within the timeout is shown as not
answering yet, and Refresh asks again. Nothing asks on a schedule, so the free hours
last.

The addresses come from the same settings the other services use (GATEWAY_URL,
OPA_URL, RISK_ENGINE_URL, RAG_SERVICE_URL, APPROVAL_SERVICE_URL and BANK_URL). A
service without one is listed as not set up, so a missing setting is visible.
"""

import time
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

import httpx2

TIMEOUT_SECONDS = 3.0
"""How long the panel waits for each service. A sleeping service takes longer; it
keeps waking after the panel stops waiting."""


class Health(StrEnum):
    READY = "ready"
    NOT_READY = "not_ready"
    NO_ANSWER = "no_answer"
    """No answer within the timeout: on the free tier, most likely waking up."""
    UNREACHABLE = "unreachable"
    NOT_SET_UP = "not_set_up"


@dataclass(frozen=True)
class Service:
    name: str
    does: str
    setting: str
    path: str


SERVICES = (
    Service(
        "Gateway", "Decides every action an agent asks for", "GATEWAY_URL", "/readyz"
    ),
    Service(
        "Bank policy (OPA)",
        "Answers the bank's rules for the gateway",
        "OPA_URL",
        "/health?bundles=true",
    ),
    Service(
        "Risk engine", "Scores how unusual an action is", "RISK_ENGINE_URL", "/readyz"
    ),
    Service(
        "Explanation service",
        "Explains decisions from the bank's policies",
        "RAG_SERVICE_URL",
        "/readyz",
    ),
    Service(
        "Approval service",
        "Holds actions for staff and signs staff in",
        "APPROVAL_SERVICE_URL",
        "/readyz",
    ),
    Service("Demo bank", "Runs the tools the gateway allows", "BANK_URL", "/readyz"),
)
SETTINGS = tuple(service.setting for service in SERVICES)
GATEWAY_NEEDS = {
    "audit": "the audit trail",
    "decisions": "its record of decisions",
    "policy": "the bank policy",
    "risk": "the risk engine",
    "explanations": "the explanation service",
    "approvals": "the approval service",
    "bank": "the demo bank",
}
"""What the gateway's readiness reports on, in the order the panel names them."""


@dataclass(frozen=True)
class Tile:
    """One service on the panel."""

    name: str
    does: str
    health: Health
    detail: str | None = None
    seconds: float | None = None


class ServiceHealth:
    """Asks each service whether it is ready. Pass ``client`` to use a test client."""

    def __init__(
        self,
        urls: Mapping[str, str],
        *,
        timeout_seconds: float = TIMEOUT_SECONDS,
        client: httpx2.Client | None = None,
    ) -> None:
        self._urls = dict(urls)
        self._timeout = timeout_seconds
        self._owns_client = client is None
        self._client = client or httpx2.Client(follow_redirects=False)

    def check(self) -> list[Tile]:
        """Every service's answer, in the order of SERVICES, asked all at once."""
        with ThreadPoolExecutor(max_workers=len(SERVICES)) as pool:
            return list(pool.map(self._ask, SERVICES))

    def check_all(self, trail: Any) -> list[Tile]:
        """Every service and the audit trail, asked all at once."""
        with ThreadPoolExecutor(max_workers=1) as pool:
            trail_answer = pool.submit(trail_tile, trail)
            return [*self.check(), trail_answer.result()]

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def _ask(self, service: Service) -> Tile:
        base = self._urls.get(service.setting)
        if not base:
            return Tile(
                service.name,
                service.does,
                Health.NOT_SET_UP,
                f"Set {service.setting} for the dashboard to check it.",
            )
        started = time.monotonic()
        try:
            response = self._client.get(
                base.rstrip("/") + service.path, timeout=self._timeout
            )
        except httpx2.TimeoutException:
            return Tile(
                service.name,
                service.does,
                Health.NO_ANSWER,
                "No answer yet. On the free hosting it may be waking up, which takes"
                " up to a minute: press Refresh in a minute.",
            )
        except httpx2.TransportError:
            return Tile(
                service.name,
                service.does,
                Health.UNREACHABLE,
                "It could not be reached.",
            )
        seconds = time.monotonic() - started
        missing = _gateway_missing(response) if service.setting == "GATEWAY_URL" else []
        detail = f"It cannot reach {_listed(missing)}." if missing else None
        if response.status_code == 200:
            return Tile(service.name, service.does, Health.READY, detail, seconds)
        return Tile(
            service.name,
            service.does,
            Health.NOT_READY,
            detail or f"It answered HTTP {response.status_code}.",
            seconds,
        )


def trail_tile(trail: Any) -> Tile:
    """The audit trail, which the dashboard reads itself as audit_reader. ``trail`` says
    whether it is ready; None when it is not set up."""
    name, does = (
        "Audit trail (PostgreSQL)",
        "Keeps every event; read here as audit_reader",
    )
    if trail is None:
        return Tile(
            name,
            does,
            Health.NOT_SET_UP,
            "Set AUDIT_READER_DATABASE_URL for the dashboard to read it.",
        )
    started = time.monotonic()
    ready = trail.ready()
    seconds = time.monotonic() - started
    if ready:
        return Tile(name, does, Health.READY, None, seconds)
    return Tile(name, does, Health.NOT_READY, "It could not be read.", seconds)


def _gateway_missing(response: httpx2.Response) -> list[str]:
    """What the gateway's readiness says is unavailable, in plain words."""
    try:
        body: Any = response.json()
    except ValueError:
        return []
    if not isinstance(body, dict):
        return []
    return [
        words
        for field, words in GATEWAY_NEEDS.items()
        if body.get(field) == "unavailable"
    ]


def _listed(names: list[str]) -> str:
    if len(names) == 1:
        return names[0]
    return ", ".join(names[:-1]) + " or " + names[-1]
