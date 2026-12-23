"""The machine learning risk score in the gateway's decision (US-04.4, ADR-003, ADR-018).

RiskCheck sends each action, with the conversation's earlier actions and the
customer's recent ones (history.py) and the agent's thresholds, to the risk engine.
A medium score holds the action for a person, a high score blocks it, both with
HIGH_RISK. A low score adds nothing. The score never allows an action another check
refused.

- After a hard stop the action is still scored, for the audit record only, so a
  decision such as AT-07's export block shows its risk too. The orchestrator makes
  sure the score cannot change that decision.
- When the risk engine cannot answer, a read-only lookup goes ahead with the outage
  noted in the audit record, and any other tool (a refund, a freeze, an address
  change) is blocked with DEPENDENCY_UNAVAILABLE (AT-12, as the Product Owner
  decided on 29 November 2026).

RiskClient raises RiskUnavailable when the engine cannot be reached, answers late,
or answers with something the gateway cannot trust.
"""

import logging
from collections.abc import Sequence
from typing import Protocol

import httpx2
from pydantic import ValidationError

from sentinel_contracts import (
    Decision,
    ReasonCode,
    RiskAssessment,
    RiskBand,
    RiskThresholds,
    ScoreRequest,
)
from sentinel_gateway.checks import (
    ActionContext,
    Check,
    CheckRecord,
    Finding,
    Stage,
    objection,
)
from sentinel_gateway.registry import ToolCategory
from sentinel_telemetry.outgoing import traced_client

SCORE_PATH = "/v1/score"
SERVICE_KEY_HEADER = "X-Service-Key"
DEFAULT_TIMEOUT_SECONDS = 1.0

HIGH_SUMMARY = (
    "The risk model rates this action as high risk next to the conversation's "
    "earlier actions, so it is blocked."
)
MEDIUM_SUMMARY = (
    "The risk model rates this action as unusual next to the conversation's earlier "
    "actions, so a person must approve it."
)
UNAVAILABLE_SUMMARY = (
    "The risk engine is not available, and only read-only lookups may go ahead "
    "without a risk score, so this action is blocked."
)

_HARD_STOPS = (Decision.BLOCK, Decision.QUARANTINE)

log = logging.getLogger("sentinel_gateway.risk")


class RiskUnavailable(Exception):
    """The risk engine could not give a score the gateway can use."""


class RiskEngine(Protocol):
    """Scores an action. RiskClient in production."""

    def score(self, request: ScoreRequest) -> RiskAssessment:
        """Return the assessment. Raise RiskUnavailable if there is none to trust."""
        ...

    def ready(self) -> bool:
        """True when the engine answers."""
        ...


class RiskClient:
    """Calls the risk engine over HTTP. Pass ``client`` to use a test client.

    ``service_key`` is RISK_ENGINE_KEY, sent in X-Service-Key with every score
    request (US-11a, ADR-009); without it the risk engine refuses them.
    """

    def __init__(
        self,
        base_url: str,
        *,
        service_key: str | None = None,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        client: httpx2.Client | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._headers = {SERVICE_KEY_HEADER: service_key} if service_key else {}
        self._owns_client = client is None
        self._client = client or traced_client(
            timeout=httpx2.Timeout(timeout_seconds), follow_redirects=False
        )

    def score(self, request: ScoreRequest) -> RiskAssessment:
        try:
            response = self._client.post(
                f"{self._base_url}{SCORE_PATH}",
                json=request.model_dump(mode="json"),
                headers=self._headers,
            )
        except httpx2.TimeoutException as exc:
            raise RiskUnavailable("the risk engine did not answer in time") from exc
        except httpx2.HTTPError as exc:
            raise RiskUnavailable("the risk engine could not be reached") from exc
        if response.status_code != 200:
            raise RiskUnavailable(
                f"the risk engine answered with HTTP {response.status_code}"
            )
        try:
            assessment = RiskAssessment.model_validate_json(response.content)
        except ValidationError as exc:
            raise RiskUnavailable(
                "the risk engine's answer is not an assessment"
            ) from exc
        if assessment.correlation_id != request.action.correlation_id:
            raise RiskUnavailable("the risk engine scored a different action")
        return assessment

    def ready(self) -> bool:
        try:
            response = self._client.get(f"{self._base_url}/readyz")
        except httpx2.HTTPError:
            return False
        return response.status_code == 200

    def close(self) -> None:
        """Close the connection pool, unless the client was passed in."""
        if self._owns_client:
            self._client.close()


class RiskCheck(Check):
    """The action and its sequence are not unusually risky (US-04, FR-07, FR-08)."""

    name = "risk_model"
    stage = Stage.RISK
    records_after_hard_stop = True

    def __init__(self, engine: RiskEngine) -> None:
        self._engine = engine

    def evaluate(
        self, context: ActionContext, earlier: Sequence[CheckRecord]
    ) -> Finding:
        record_only = any(r.finding.decision in _HARD_STOPS for r in earlier)
        try:
            request = ScoreRequest(
                action=context.request,
                history=list(context.activity().recent),
                thresholds=_thresholds(context),
            )
            assessment = self._engine.score(request)
        except Exception as exc:
            log.warning(
                "no risk score for %s",
                context.request.correlation_id,
                exc_info=True,
            )
            return _unavailable(context, exc, record_only=record_only)

        details = {
            "assessment": assessment.model_dump(mode="json"),
            "record_only": record_only,
        }
        version = assessment.model_version
        if record_only or assessment.risk_band is RiskBand.LOW:
            return Finding(model_version=version, details=details)
        high = assessment.risk_band is RiskBand.HIGH
        return Finding(
            decision=Decision.BLOCK if high else Decision.HUMAN_REVIEW,
            reasons=(ReasonCode.HIGH_RISK,),
            summary=HIGH_SUMMARY if high else MEDIUM_SUMMARY,
            model_version=version,
            details=details,
        )


def _thresholds(context: ActionContext) -> RiskThresholds | None:
    agent = context.agent
    if agent is None:
        return None
    return RiskThresholds(
        review_threshold=agent.review_threshold,
        block_threshold=agent.block_threshold,
    )


def _unavailable(
    context: ActionContext, exc: Exception, *, record_only: bool
) -> Finding:
    details = {
        "risk_engine": "unavailable",
        "error": str(exc) if isinstance(exc, RiskUnavailable) else type(exc).__name__,
        "record_only": record_only,
    }
    tool = context.tool
    if record_only or (tool is not None and tool.category is ToolCategory.READ):
        return Finding(details=details)
    return objection(
        Decision.BLOCK,
        ReasonCode.DEPENDENCY_UNAVAILABLE,
        summary=UNAVAILABLE_SUMMARY,
        **details,
    )
