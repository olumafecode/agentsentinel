"""The gateway's calls to the approval service (US-03.2, ADR-020).

When the orchestrator decides HUMAN_REVIEW, the gateway hands the held action to the
approval service and records the approval ID in its decision. If the service cannot
be reached, or answers with something the gateway cannot trust, the action is
blocked with DEPENDENCY_UNAVAILABLE instead (service.py), so nothing is held without
a request a person can see.

Later the settlement worker (settlement.py) collects the requests staff have
settled and reports what the gateway did with each. Every call carries
APPROVAL_SERVICE_KEY in X-Service-Key.

When an administrator uses the kill switch or releases an agent (control.py), the
gateway asks the approval service who their staff token belongs to
(``GET /v1/staff/me``), sending only that token (StaffClient, ADR-024).
"""

import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Protocol, runtime_checkable

import httpx2
from pydantic import TypeAdapter, ValidationError

from sentinel_contracts import (
    ApprovalClosure,
    ApprovalRequest,
    ApprovalTicket,
    HeldAction,
    ProtectedActionRequest,
    RiskAssessment,
    SettledApproval,
    StaffMember,
)
from sentinel_gateway.orchestrator import Verdict
from sentinel_telemetry.outgoing import traced_client
from sentinel_telemetry.readiness import ANSWER_SECONDS

HELD_PATH = "/v1/held"
SETTLED_PATH = "/v1/held/settled"
CLOSURE_PATH = "/v1/held/{approval_id}/closure"
STAFF_PATH = "/v1/staff/me"
SERVICE_KEY_HEADER = "X-Service-Key"
DEFAULT_TIMEOUT_SECONDS = 3.0
"""Vera waits while an action is held, so the approval service gets little time."""
MAX_SETTLED_BATCH = 50

_SETTLED = TypeAdapter(list[SettledApproval])

log = logging.getLogger("sentinel_gateway.approvals")


class ApprovalsUnavailable(Exception):
    """The approval service gave no answer the gateway can use."""


@runtime_checkable
class ApprovalDesk(Protocol):
    """Everything the gateway asks of the approval service. ApprovalClient in
    production."""

    def request_approval(
        self, request: ProtectedActionRequest, verdict: Verdict
    ) -> str:
        """Hold the action and return its approval ID, such as APR-000007."""
        ...

    def settled(self, limit: int = MAX_SETTLED_BATCH) -> list[SettledApproval]:
        """Settled requests the gateway has not acted on yet, oldest first."""
        ...

    def close_request(
        self, approval_id: str, closure: ApprovalClosure
    ) -> ApprovalRequest:
        """Report what the gateway did with a settled request."""
        ...

    def ready(self) -> bool: ...


class ApprovalClient:
    """Calls the approval service over HTTP. Pass ``client`` to use a test client."""

    def __init__(
        self,
        base_url: str,
        *,
        service_key: str,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        client: httpx2.Client | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._headers = {SERVICE_KEY_HEADER: service_key}
        self._owns_client = client is None
        self._client = client or traced_client(
            timeout=httpx2.Timeout(timeout_seconds), follow_redirects=False
        )
        self._clock = clock

    def request_approval(
        self, request: ProtectedActionRequest, verdict: Verdict
    ) -> str:
        action = HeldAction(
            request=request,
            reason=verdict.summary,
            reason_codes=list(verdict.reasons),
            risk=_assessment(verdict),
            held_at=datetime.fromtimestamp(self._clock(), tz=UTC),
        )
        response = self._send("POST", HELD_PATH, json=action.model_dump(mode="json"))
        if response.status_code not in (200, 201):
            raise ApprovalsUnavailable(
                f"the approval service answered with HTTP {response.status_code}"
            )
        ticket = _parse(ApprovalTicket.model_validate_json, response.content)
        return ticket.approval_id

    def settled(self, limit: int = MAX_SETTLED_BATCH) -> list[SettledApproval]:
        response = self._send("GET", SETTLED_PATH, params={"limit": limit})
        if response.status_code != 200:
            raise ApprovalsUnavailable(
                f"the approval service answered with HTTP {response.status_code}"
            )
        return _parse(_SETTLED.validate_json, response.content)

    def close_request(
        self, approval_id: str, closure: ApprovalClosure
    ) -> ApprovalRequest:
        response = self._send(
            "POST",
            CLOSURE_PATH.format(approval_id=approval_id),
            json=closure.model_dump(mode="json"),
        )
        if response.status_code != 200:
            raise ApprovalsUnavailable(
                f"the approval service answered with HTTP {response.status_code} "
                f"when {approval_id} was closed"
            )
        return _parse(ApprovalRequest.model_validate_json, response.content)

    def ready(self) -> bool:
        # A client passed in, such as a test client, keeps its own timeouts.
        timeout = {"timeout": ANSWER_SECONDS} if self._owns_client else {}
        try:
            response = self._client.get(f"{self._base_url}/readyz", **timeout)
        except httpx2.HTTPError:
            return False
        return response.status_code == 200

    def close(self) -> None:
        """Close the connection pool, unless the client was passed in."""
        if self._owns_client:
            self._client.close()

    def _send(self, method: str, path: str, **kwargs: object) -> httpx2.Response:
        try:
            return self._client.request(
                method, f"{self._base_url}{path}", headers=self._headers, **kwargs
            )
        except httpx2.TimeoutException as exc:
            raise ApprovalsUnavailable(
                "the approval service did not answer in time"
            ) from exc
        except httpx2.HTTPError as exc:
            raise ApprovalsUnavailable(
                "the approval service could not be reached"
            ) from exc


class StaffUnknown(Exception):
    """The token does not belong to a signed-in member of staff whose account is
    still active."""


class StaffDirectory(Protocol):
    """Tells who a staff token belongs to. StaffClient in production."""

    def member(self, token: str) -> StaffMember:
        """The member of staff signed in with ``token``. Raises StaffUnknown when
        nobody is, and ApprovalsUnavailable when the answer cannot be had."""
        ...


class StaffClient:
    """Asks the approval service who a staff token belongs to. Pass ``client`` to
    use a test client."""

    def __init__(
        self,
        base_url: str,
        *,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        client: httpx2.Client | None = None,
    ) -> None:
        self._url = base_url.rstrip("/") + STAFF_PATH
        self._owns_client = client is None
        self._client = client or traced_client(
            timeout=httpx2.Timeout(timeout_seconds), follow_redirects=False
        )

    def member(self, token: str) -> StaffMember:
        try:
            response = self._client.get(
                self._url, headers={"Authorization": f"Bearer {token}"}
            )
        except httpx2.TimeoutException as exc:
            raise ApprovalsUnavailable(
                "the approval service did not answer in time"
            ) from exc
        except httpx2.HTTPError as exc:
            raise ApprovalsUnavailable(
                "the approval service could not be reached"
            ) from exc
        if response.status_code == 401:
            raise StaffUnknown("the staff token is not valid")
        if response.status_code != 200:
            raise ApprovalsUnavailable(
                f"the approval service answered with HTTP {response.status_code}"
            )
        return _parse(StaffMember.model_validate_json, response.content)

    def close(self) -> None:
        """Close the connection pool, unless the client was passed in."""
        if self._owns_client:
            self._client.close()


def _assessment(verdict: Verdict) -> RiskAssessment | None:
    """The risk engine's assessment, if the action was scored and it reads back."""
    assessment = verdict.risk_assessment
    if assessment is None:
        return None
    try:
        return RiskAssessment.model_validate(assessment)
    except ValidationError:
        log.warning("the risk assessment could not be sent with the held action")
        return None


def _parse[T](read: Callable[[bytes], T], content: bytes) -> T:
    try:
        return read(content)
    except ValidationError as exc:
        raise ApprovalsUnavailable(
            "the approval service's answer is not what the gateway expects"
        ) from exc
