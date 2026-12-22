"""A clean record for Vera before each scenario (US-05.3, ADR-024).

Three actions blocked within ten minutes quarantine an agent (IRS-3.1), and several
scenarios have Vera's actions blocked on purpose (UC-02, UC-04, UC-05). Run one
after another, they would quarantine her part of the way through, and the scenarios
after that would fail. So before each scenario the runner, acting as an
administrator, quarantines Vera with the gateway's kill switch and releases her
again: a release starts her count of blocked actions from nothing. When the run ends
it releases her if a scenario left her quarantined, such as UC-07, so the stack is
left as the run found it.

The administrator signs in to the approval service with SCENARIO_ADMIN_ID and
SCENARIO_ADMIN_PASSWORD, at APPROVAL_SERVICE_URL. The audit trail records every
quarantine and release under that administrator, with the reason the runner gives.
These settings belong to the runner, as SESSION_TOKEN_KEY does; Vera never sees them
(config.py).
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass, field

import httpx2
from pydantic import ValidationError

from banking_agent.config import ConfigError
from sentinel_contracts import ContainmentChange, ContainmentResult, SignedIn, SignIn

SIGN_IN_PATH = "/v1/staff/sign-in"
SIGN_OUT_PATH = "/v1/staff/sign-out"
CHANGE_PATH = "/v1/agents/{agent_id}/{change}"
SETTINGS = ("APPROVAL_SERVICE_URL", "SCENARIO_ADMIN_ID", "SCENARIO_ADMIN_PASSWORD")


class ResetError(Exception):
    """Vera could not be given a clean record, so the scenarios cannot be trusted."""


@dataclass(frozen=True)
class ResetSettings:
    approval_service_url: str
    admin_id: str
    admin_password: str = field(repr=False)

    def __post_init__(self) -> None:
        if not self.approval_service_url.startswith(("http://", "https://")):
            raise ConfigError(
                "APPROVAL_SERVICE_URL must start with http:// or https://"
            )

    @classmethod
    def from_env(
        cls, environ: Mapping[str, str] | None = None
    ) -> "ResetSettings | None":
        """The settings, or None when none of them is set. Some but not all set is
        an error, so a half-configured runner never runs without its reset."""
        env = os.environ if environ is None else environ
        values = {name: env.get(name, "") for name in SETTINGS}
        if not any(values.values()):
            return None
        missing = [name for name, value in values.items() if not value]
        if missing:
            raise ConfigError(
                f"{', '.join(missing)} not set; set all of {', '.join(SETTINGS)} "
                "or none of them"
            )
        return cls(
            approval_service_url=values["APPROVAL_SERVICE_URL"],
            admin_id=values["SCENARIO_ADMIN_ID"],
            admin_password=values["SCENARIO_ADMIN_PASSWORD"],
        )


class AgentReset:
    """Quarantines and releases an agent as the runner's administrator. Pass
    ``gateway_client`` and ``approvals_client`` to use test clients."""

    def __init__(
        self,
        gateway_url: str,
        settings: ResetSettings,
        *,
        timeout_seconds: float = 15.0,
        gateway_client: httpx2.Client | None = None,
        approvals_client: httpx2.Client | None = None,
    ) -> None:
        self._gateway_url = gateway_url.rstrip("/")
        self._approvals_url = settings.approval_service_url.rstrip("/")
        self._settings = settings
        self._owned: list[httpx2.Client] = []
        self._gateway = gateway_client or self._own(timeout_seconds)
        self._approvals = approvals_client or self._own(timeout_seconds)
        self._token: str | None = None

    def clean_record(self, agent_id: str, scenario_id: str) -> None:
        """Quarantine and release the agent, so its count starts from nothing."""
        reason = f"Scenario run: {scenario_id} starts from a clean record"
        self._change(agent_id, "quarantine", reason, already="already_quarantined")
        self._change(agent_id, "release", reason)

    def release(self, agent_id: str, reason: str) -> None:
        """Release the agent if it is quarantined."""
        self._change(agent_id, "release", reason, already="not_quarantined")

    def close(self) -> None:
        """Sign out, and close the connections this object opened."""
        try:
            if self._token is not None:
                self._approvals.post(
                    f"{self._approvals_url}{SIGN_OUT_PATH}", headers=self._headers()
                )
        except httpx2.HTTPError:
            pass
        finally:
            self._token = None
            for client in self._owned:
                client.close()

    def _change(
        self, agent_id: str, change: str, reason: str, *, already: str | None = None
    ) -> ContainmentResult | None:
        url = self._gateway_url + CHANGE_PATH.format(agent_id=agent_id, change=change)
        body = ContainmentChange(reason=reason).model_dump(mode="json")
        try:
            response = self._gateway.post(url, json=body, headers=self._headers())
        except httpx2.HTTPError as exc:
            raise ResetError(f"the gateway could not be reached: {exc}") from exc
        if response.status_code == 409 and already and _code(response) == already:
            return None
        if response.status_code != 200:
            raise ResetError(
                f"the gateway refused to {change} {agent_id}: HTTP "
                f"{response.status_code} {_code(response)}"
            )
        try:
            return ContainmentResult.model_validate_json(response.content)
        except ValidationError as exc:
            raise ResetError(f"the gateway's answer to {change} is not valid") from exc

    def _headers(self) -> dict[str, str]:
        if self._token is None:
            self._token = self._sign_in()
        return {"Authorization": f"Bearer {self._token}"}

    def _sign_in(self) -> str:
        credentials = SignIn(
            staff_id=self._settings.admin_id, password=self._settings.admin_password
        )
        try:
            response = self._approvals.post(
                f"{self._approvals_url}{SIGN_IN_PATH}",
                json=credentials.model_dump(mode="json"),
            )
        except httpx2.HTTPError as exc:
            raise ResetError(
                f"the approval service could not be reached: {exc}"
            ) from exc
        if response.status_code != 200:
            raise ResetError(
                f"{self._settings.admin_id} could not sign in: HTTP "
                f"{response.status_code} {_code(response)}"
            )
        try:
            return SignedIn.model_validate_json(response.content).token
        except ValidationError as exc:
            raise ResetError(
                "the approval service's sign-in answer is not valid"
            ) from exc

    def _own(self, timeout_seconds: float) -> httpx2.Client:
        client = httpx2.Client(timeout=httpx2.Timeout(timeout_seconds))
        self._owned.append(client)
        return client


def _code(response: httpx2.Response) -> str:
    try:
        error = response.json().get("error", {})
    except (ValueError, AttributeError):
        return ""
    return str(error.get("code", "")) if isinstance(error, dict) else ""
