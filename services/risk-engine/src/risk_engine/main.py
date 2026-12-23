"""HTTP interface of the risk engine (US-04.3).

POST /v1/score takes one action with the conversation's earlier actions and the
customer's recent ones, and answers with a RiskAssessment: the score, its band and
the model version. The engine keeps no state, so the gateway sends the history with
every request (ADR-018). GET /v1/model returns the model card.

Every /v1 endpoint needs RISK_ENGINE_KEY in X-Service-Key, which only the gateway
holds: on Render every service has a public address (US-11a, ADR-009). The health
checks need no key.

Run with:  uvicorn risk_engine.main:create_app --factory --port 8002
"""

import hashlib
import hmac
import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, Any, NoReturn

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyHeader
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from risk_engine import __version__
from risk_engine.card import ModelCard
from risk_engine.config import Settings
from risk_engine.model import RiskModel
from sentinel_contracts import RiskAssessment, ScoreRequest
from sentinel_telemetry import about, start

MAX_BODY_BYTES = 1024 * 1024
"""Enough for a full history of 500 actions."""

MAX_ERRORS_SHOWN = 3
SERVICE_KEY_HEADER = "X-Service-Key"

log = logging.getLogger("risk_engine")

_service_key = APIKeyHeader(
    name=SERVICE_KEY_HEADER,
    auto_error=False,
    scheme_name="ServiceKey",
    description="RISK_ENGINE_KEY, held only by the gateway",
)


class RequestError(Exception):
    """A score request the engine refuses."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


def create_app(
    settings: Settings | None = None,
    *,
    model: RiskModel | None = None,
    clock: Callable[[], float] = time.time,
) -> FastAPI:
    """Build the risk engine. Loads the packaged model unless one is given.

    The model and the service key are checked before the app is built, so a missing,
    changed or incompatible model, or a missing or short RISK_ENGINE_KEY, stops the
    service from starting at all.
    """
    # Before anything else, so every line the service logs is JSON.
    telemetry = start("risk-engine", __version__)
    settings = settings or Settings.from_env()
    key_digest = _digest(settings.require_service_key())
    if model is None:
        model = RiskModel.load(settings.model_dir)
    card = model.card

    def gateway(key: Annotated[str | None, Depends(_service_key)]) -> None:
        if not key:
            raise RequestError(
                401,
                "missing_service_key",
                f"send the service key in {SERVICE_KEY_HEADER}",
            )
        if not hmac.compare_digest(_digest(key), key_digest):
            log.warning("refused a call with a wrong service key")
            raise RequestError(
                401, "invalid_service_key", "the service key is not valid"
            )

    app = FastAPI(
        title="AgentSentinel risk engine",
        version=__version__,
        description="Scores an action and its recent sequence. The score is advisory.",
        telemetry=telemetry,
    )

    @app.exception_handler(RequestError)
    async def request_error(_: Request, exc: RequestError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": exc.code, "message": exc.message}},
        )

    @app.get("/healthz", tags=["health"])
    def healthz() -> dict[str, str]:
        """Liveness: the process is running."""
        return {"status": "ok"}

    @app.get("/readyz", tags=["health"])
    def readyz() -> dict[str, str]:
        """Readiness: the model is loaded. The service does not start without it."""
        return {
            "status": "ready",
            "model_version": card.model_version,
            "feature_schema_version": card.feature_schema_version,
            "algorithm": card.algorithm,
        }

    @app.get(
        "/v1/model",
        tags=["model"],
        response_model=ModelCard,
        dependencies=[Depends(gateway)],
        responses={401: {"description": "The service key is missing or wrong"}},
    )
    def model_card() -> ModelCard:
        """The model card: versions, thresholds, settings and validation results."""
        return card

    @app.post(
        "/v1/score",
        tags=["score"],
        response_model=RiskAssessment,
        openapi_extra=_request_body(app),
        dependencies=[Depends(gateway)],
        responses={
            400: {"description": "The body is not JSON"},
            401: {"description": "The service key is missing or wrong"},
            413: {"description": "The body is larger than 1 MB"},
            422: {"description": "The body is not a valid score request"},
        },
    )
    async def score(request: Request) -> JSONResponse:
        """Score one action. The thresholds in the request set the band, and the
        model's tuned thresholds do when the request has none."""
        score_request = _parse(await _read_body(request))
        about(score_request.action.correlation_id)
        assessed_at = datetime.fromtimestamp(clock(), UTC)
        assessment = await run_in_threadpool(
            model.assess, score_request, assessed_at=assessed_at
        )
        return JSONResponse(assessment.model_dump(mode="json"))

    return app


def _request_body(app: FastAPI) -> dict[str, Any]:
    """Describe the ScoreRequest body in /docs.

    The endpoint reads its body itself, to limit its size before parsing, so FastAPI
    cannot describe it on its own. The schema's definitions are added to the
    document's components when it is first built.
    """
    schema = ScoreRequest.model_json_schema(ref_template="#/components/schemas/{model}")
    definitions = schema.pop("$defs", {})
    build = app.openapi

    def openapi() -> dict[str, Any]:
        if app.openapi_schema is None:
            document = build()
            schemas = document.setdefault("components", {}).setdefault("schemas", {})
            for name, definition in {**definitions, "ScoreRequest": schema}.items():
                schemas.setdefault(name, definition)
        return app.openapi_schema

    app.openapi = openapi  # type: ignore[method-assign]
    return {
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {
                    "schema": {"$ref": "#/components/schemas/ScoreRequest"}
                }
            },
        }
    }


async def _read_body(request: Request) -> bytes:
    length = request.headers.get("Content-Length")
    if length and length.isdigit() and int(length) > MAX_BODY_BYTES:
        _too_large()
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY_BYTES:
            _too_large()
    return bytes(body)


def _parse(raw: bytes) -> ScoreRequest:
    try:
        return ScoreRequest.model_validate_json(raw)
    except ValidationError as exc:
        errors = exc.errors(include_url=False, include_input=False)
        if any(error["type"] == "json_invalid" for error in errors):
            raise RequestError(
                400, "invalid_json", "the request body must be JSON"
            ) from exc
        shown = "; ".join(
            f"{'.'.join(str(part) for part in error['loc']) or 'body'}: {error['msg']}"
            for error in errors[:MAX_ERRORS_SHOWN]
        )
        more = len(errors) - MAX_ERRORS_SHOWN
        if more > 0:
            shown += f"; and {more} more"
        raise RequestError(422, "invalid_request", shown) from exc


def _digest(secret: str) -> bytes:
    return hashlib.sha256(secret.encode("utf-8")).digest()


def _too_large() -> NoReturn:
    raise RequestError(413, "body_too_large", "the request body is larger than 1 MB")
