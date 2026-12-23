"""The approval service's staff endpoints, called on behalf of whoever is signed in.

The dashboard holds no rules of its own about who may do what: every call carries
the member of staff's token, and the approval service decides (ADR-020). The
dashboard only hides what a role cannot use, so nobody is offered a button that
would be refused.
"""

from collections.abc import Mapping, Sequence
from typing import Any

import httpx2
from pydantic import TypeAdapter, ValidationError

from sentinel_contracts import (
    AdminChange,
    ApprovalDetail,
    ApprovalSettings,
    SignedIn,
    StaffMember,
)
from sentinel_telemetry.outgoing import traced_client

_DETAILS = TypeAdapter(list[ApprovalDetail])
_STAFF = TypeAdapter(list[StaffMember])
_CHANGES = TypeAdapter(list[AdminChange])


class ApiError(Exception):
    """The approval service refused the call. ``message`` is the service's own."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


class ApiUnavailable(Exception):
    """The approval service gave no answer the dashboard can use."""


class StaffApi:
    """Calls the approval service. Pass ``client`` to use a test client."""

    def __init__(
        self,
        base_url: str,
        *,
        timeout_seconds: float = 5.0,
        client: httpx2.Client | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._owns_client = client is None
        self._client = client or traced_client(
            timeout=httpx2.Timeout(timeout_seconds), follow_redirects=False
        )

    def sign_in(self, staff_id: str, password: str) -> SignedIn:
        response = self._call(
            "POST",
            "/v1/staff/sign-in",
            None,
            json={"staff_id": staff_id, "password": password},
        )
        return _read(SignedIn.model_validate_json, response)

    def sign_out(self, token: str) -> None:
        self._call("POST", "/v1/staff/sign-out", token)

    def me(self, token: str) -> StaffMember:
        return _read(
            StaffMember.model_validate_json, self._call("GET", "/v1/staff/me", token)
        )

    def approvals(
        self,
        token: str,
        *,
        statuses: Sequence[str] = (),
        kind: str | None = None,
        limit: int = 200,
    ) -> list[ApprovalDetail]:
        params: dict[str, Any] = {"limit": limit, "order": "newest"}
        if statuses:
            params["status"] = list(statuses)
        if kind:
            params["kind"] = kind
        response = self._call("GET", "/v1/approvals", token, params=params)
        return _read(_DETAILS.validate_json, response)

    def approval(self, token: str, approval_id: str) -> ApprovalDetail:
        response = self._call("GET", f"/v1/approvals/{approval_id}", token)
        return _read(ApprovalDetail.model_validate_json, response)

    def review(
        self, token: str, approval_id: str, decision: str, comment: str
    ) -> ApprovalDetail:
        response = self._call(
            "POST",
            f"/v1/approvals/{approval_id}/review",
            token,
            json={"decision": decision, "comment": comment},
        )
        return _read(ApprovalDetail.model_validate_json, response)

    def decide(
        self, token: str, approval_id: str, decision: str, comment: str
    ) -> ApprovalDetail:
        response = self._call(
            "POST",
            f"/v1/approvals/{approval_id}/decision",
            token,
            json={"decision": decision, "comment": comment},
        )
        return _read(ApprovalDetail.model_validate_json, response)

    def report(self, token: str, params: Mapping[str, Any]) -> httpx2.Response:
        """The CSV report, as the approval service sent it."""
        return self._call("GET", "/v1/reports/approvals.csv", token, params=params)

    def staff(self, token: str) -> list[StaffMember]:
        return _read(_STAFF.validate_json, self._call("GET", "/v1/staff", token))

    def create_staff(
        self,
        token: str,
        *,
        staff_id: str,
        display_name: str,
        roles: Sequence[str],
        password: str,
    ) -> StaffMember:
        response = self._call(
            "POST",
            "/v1/staff",
            token,
            json={
                "staff_id": staff_id,
                "display_name": display_name,
                "roles": list(roles),
                "password": password,
            },
        )
        return _read(StaffMember.model_validate_json, response)

    def change_staff(
        self, token: str, staff_id: str, change: Mapping[str, Any]
    ) -> StaffMember:
        response = self._call("PATCH", f"/v1/staff/{staff_id}", token, json=change)
        return _read(StaffMember.model_validate_json, response)

    def settings(self, token: str) -> ApprovalSettings:
        return _read(
            ApprovalSettings.model_validate_json,
            self._call("GET", "/v1/settings", token),
        )

    def set_lapse(self, token: str, minutes: int) -> ApprovalSettings:
        response = self._call(
            "PUT", "/v1/settings", token, json={"lapse_minutes": minutes}
        )
        return _read(ApprovalSettings.model_validate_json, response)

    def admin_changes(self, token: str, limit: int = 200) -> list[AdminChange]:
        response = self._call(
            "GET", "/v1/admin-changes", token, params={"limit": limit}
        )
        return _read(_CHANGES.validate_json, response)

    def ready(self) -> bool:
        try:
            response = self._client.get(f"{self._base_url}/readyz")
        except httpx2.HTTPError:
            return False
        return response.status_code == 200

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def _call(
        self, method: str, path: str, token: str | None, **kwargs: Any
    ) -> httpx2.Response:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        try:
            response = self._client.request(
                method, f"{self._base_url}{path}", headers=headers, **kwargs
            )
        except httpx2.HTTPError as exc:
            raise ApiUnavailable("the approval service could not be reached") from exc
        if response.status_code >= 500:
            raise ApiUnavailable(
                f"the approval service answered with HTTP {response.status_code}"
            )
        if response.status_code >= 400:
            raise _error(response)
        return response


def _error(response: httpx2.Response) -> ApiError:
    try:
        body = response.json()["error"]
        return ApiError(response.status_code, str(body["code"]), str(body["message"]))
    except (ValueError, KeyError, TypeError):
        return ApiError(
            response.status_code, "refused", "the approval service refused the request"
        )


def _read[T](parse: Any, response: httpx2.Response) -> T:
    try:
        return parse(response.content)
    except ValidationError as exc:
        raise ApiUnavailable(
            "the approval service's answer is not what the dashboard expects"
        ) from exc
