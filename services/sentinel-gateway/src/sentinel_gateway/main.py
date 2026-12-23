"""HTTP interface of the Sentinel Gateway (US-18.2).

POST /v1/actions/evaluate is the only way an agent's action reaches a bank tool. The
agent proves who it is with its API key and sends the customer's session token; the
gateway decides, and forwards an allowed action to the bank with a single-use
execution token (ADR-001, ADR-010, ADR-012). An action held for a person waits in the
approval service; a worker thread pays or stops it once staff have settled it
(ADR-020, ADR-021).

POST /v1/agents/{agent_id}/quarantine and /release are the kill switch and release,
for administrators, who send their staff token (control.py, ADR-024).

Run with:  uvicorn sentinel_gateway.main:create_app --factory --port 8000
"""

import json
import logging
import time
from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import asynccontextmanager
from typing import Any, NoReturn

import httpx2
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from sentinel_audit.store import AuditStore
from sentinel_contracts import (
    SESSION_HEADER,
    ActionOutcome,
    ContainmentChange,
    ContainmentResult,
    ProtectedActionRequest,
)
from sentinel_gateway import __version__
from sentinel_gateway.approvals import (
    ApprovalClient,
    ApprovalDesk,
    StaffClient,
    StaffDirectory,
)
from sentinel_gateway.audit import (
    AuditSink,
    AuditUnavailable,
    JsonLinesAuditSink,
    close_sink,
    sink_ready,
)
from sentinel_gateway.auth import AgentKeyring, bearer_credentials
from sentinel_gateway.bank import BankClient, BankOwnershipLookup
from sentinel_gateway.checks import Check
from sentinel_gateway.config import ConfigError, Settings
from sentinel_gateway.containment import containment_for
from sentinel_gateway.control import AgentControl, ControlRefused
from sentinel_gateway.decisions import (
    CorrelationConflict,
    DecisionInProgress,
    DecisionRecord,
    DecisionRecordUnavailable,
    decisions_for,
)
from sentinel_gateway.explanations import (
    DEFAULT_WORKERS,
    ExplanationRecorder,
    ExplanationService,
    RagClient,
)
from sentinel_gateway.history import history_for
from sentinel_gateway.measures import start_counts
from sentinel_gateway.orchestrator import Orchestrator
from sentinel_gateway.pipeline import default_checks, payment_checks
from sentinel_gateway.policy import OpaClient, PolicyEngine
from sentinel_gateway.registry import AgentRegistry, ToolRegistry
from sentinel_gateway.risk import RiskClient, RiskEngine
from sentinel_gateway.service import ApprovalRequester, Gateway, sent_correlation_id
from sentinel_gateway.settlement import Settlement, SettlementWorker, trail_for
from sentinel_telemetry import about, start

MAX_BODY_BYTES = 64 * 1024
CORRELATION_HEADER = "X-Correlation-ID"
REPLAY_HEADER = "X-Idempotent-Replay"

log = logging.getLogger("sentinel_gateway")


class GatewayError(Exception):
    """A request the gateway refuses before it can evaluate the action."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.headers = headers


def create_app(
    settings: Settings | None = None,
    *,
    agents: AgentRegistry | None = None,
    tools: ToolRegistry | None = None,
    checks: Iterable[Check] | None = None,
    bank_client: httpx2.Client | None = None,
    audit: AuditSink | None = None,
    policy: PolicyEngine | None = None,
    risk: RiskEngine | None = None,
    risk_client: httpx2.Client | None = None,
    approvals: ApprovalRequester | None = None,
    approvals_client: httpx2.Client | None = None,
    staff: StaffDirectory | None = None,
    settle_in_background: bool = True,
    explainer: ExplanationService | None = None,
    explainer_client: httpx2.Client | None = None,
    explanation_workers: int = DEFAULT_WORKERS,
    decisions: DecisionRecord | None = None,
    clock: Callable[[], float] = time.time,
) -> FastAPI:
    """Build the gateway. Reads settings from the environment when none are given.

    ``checks`` replaces the standard checks from pipeline.default_checks, ``policy``
    replaces the OPA client at OPA_URL, ``risk`` the risk engine client at
    RISK_ENGINE_URL and ``explainer`` the explanation service client at
    RAG_SERVICE_URL, for tests. ``risk_client`` and ``explainer_client`` are HTTP
    clients for those services, such as test clients. With ``explanation_workers=0``
    each explanation is recorded before the gateway answers, which the tests use.

    ``approvals`` replaces the approval service client, which is built only when
    APPROVAL_SERVICE_KEY is set, and ``approvals_client`` is an HTTP client for it.
    When the approvals object can also hand back settled requests, settled actions
    are paid or stopped by ``app.state.settlement``, every
    SETTLEMENT_INTERVAL_SECONDS while the app runs unless ``settle_in_background``
    is False; tests call ``app.state.settlement.run_once()`` themselves.

    ``staff`` replaces the client that asks the approval service at
    APPROVAL_SERVICE_URL who a staff token belongs to, for the kill switch and
    release; it uses ``approvals_client`` too.

    ``decisions`` replaces the record of decisions by correlation ID, which is in
    PostgreSQL beside the audit trail when the audit sink is the PostgreSQL store,
    and in memory otherwise (decisions.py).
    """
    # Before anything else, so every line the service logs is JSON.
    telemetry = start("gateway", __version__, own_traces=True)
    settings = settings or Settings.from_env()
    agents = AgentRegistry.load() if agents is None else agents
    tools = ToolRegistry.load() if tools is None else tools
    unregistered = settings.agent_keys.agent_ids - agents.ids()
    if unregistered:
        raise ConfigError(
            f"AGENT_KEYS has keys for agents that are not registered: {sorted(unregistered)}"
        )

    bank = BankClient(
        settings.bank_url,
        timeout_seconds=settings.bank_timeout_seconds,
        client=bank_client,
        clock=clock,
    )
    owns_policy = policy is None
    if policy is None:
        policy = OpaClient(
            settings.opa_url,
            token=settings.opa_token,
            timeout_seconds=settings.opa_timeout_seconds,
        )
    owns_risk = risk is None
    if risk is None:
        risk = RiskClient(
            settings.risk_engine_url,
            service_key=settings.risk_engine_key,
            timeout_seconds=settings.risk_timeout_seconds,
            client=risk_client,
        )
    ownership = BankOwnershipLookup(
        bank,
        key=settings.execution_token_key,
        audience=settings.bank_audience,
        clock=clock,
    )
    if checks is None:
        checks = default_checks(ownership=ownership, policy=policy, risk=risk)
    orchestrator = Orchestrator(checks)
    owns_audit = audit is None
    if audit is None:
        audit = (
            AuditStore.connect(settings.audit_database_url)
            if settings.audit_database_url
            else JsonLinesAuditSink()
        )
    owns_explainer = explainer is None
    if explainer is None:
        explainer = RagClient(
            settings.rag_service_url,
            service_key=settings.rag_service_key,
            timeout_seconds=settings.rag_timeout_seconds,
            client=explainer_client,
        )
    explanations = ExplanationRecorder(
        explainer, audit, workers=explanation_workers, clock=clock
    )
    owns_approvals = approvals is None
    if approvals is None and settings.approval_service_key:
        approvals = ApprovalClient(
            settings.approval_service_url,
            service_key=settings.approval_service_key,
            timeout_seconds=settings.approval_timeout_seconds,
            client=approvals_client,
            clock=clock,
        )
    settlement = None
    if isinstance(approvals, ApprovalDesk):
        settlement = Settlement(
            approvals=approvals,
            orchestrator=Orchestrator(
                payment_checks(ownership=ownership, policy=policy)
            ),
            agents=agents,
            tools=tools,
            bank=bank,
            audit=audit,
            trail=trail_for(audit),
            settings=settings,
            containment=containment_for(audit),
            explanations=explanations,
            clock=clock,
        )
    worker = (
        SettlementWorker(
            settlement, interval_seconds=settings.settlement_interval_seconds
        )
        if settlement is not None and settle_in_background
        else None
    )
    containment = containment_for(audit)
    record = decisions if decisions is not None else decisions_for(audit, clock=clock)
    owns_staff = staff is None
    if staff is None:
        staff = StaffClient(
            settings.approval_service_url,
            timeout_seconds=settings.approval_timeout_seconds,
            client=approvals_client,
        )
    control = AgentControl(
        agents=agents,
        containment=containment,
        trail=trail_for(audit),
        audit=audit,
        staff=staff,
        clock=clock,
    )
    gateway = Gateway(
        settings=settings,
        agents=agents,
        tools=tools,
        orchestrator=orchestrator,
        decisions=record,
        bank=bank,
        audit=audit,
        history=history_for(audit),
        containment=containment,
        approvals=approvals,
        explanations=explanations,
        clock=clock,
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if worker is not None:
            worker.start()
        yield
        if worker is not None:
            worker.stop(timeout=settings.bank_timeout_seconds * 2)
        if owns_approvals and isinstance(approvals, ApprovalClient):
            approvals.close()
        if owns_staff and isinstance(staff, StaffClient):
            staff.close()
        explanations.close(timeout=settings.rag_timeout_seconds)
        if owns_explainer and isinstance(explainer, RagClient):
            explainer.close()
        bank.close()
        if owns_policy and isinstance(policy, OpaClient):
            policy.close()
        if owns_risk and isinstance(risk, RiskClient):
            risk.close()
        if owns_audit:
            close_sink(audit)

    app = FastAPI(
        title="AgentSentinel Sentinel Gateway",
        version=__version__,
        description="Every protected action an agent proposes is decided here first.",
        lifespan=lifespan,
        telemetry=telemetry,
    )
    start_counts()
    app.state.explanations = explanations
    app.state.settlement = settlement

    @app.exception_handler(GatewayError)
    async def gateway_error(_: Request, exc: GatewayError) -> JSONResponse:
        return _error(exc.status_code, exc.code, exc.message, exc.headers)

    @app.exception_handler(CorrelationConflict)
    async def correlation_conflict(
        _: Request, exc: CorrelationConflict
    ) -> JSONResponse:
        log.warning("refused a reused correlation ID %s", exc.correlation_id)
        return _error(
            409,
            "correlation_id_conflict",
            "this correlation ID was already used for a different request",
        )

    @app.exception_handler(DecisionInProgress)
    async def decision_in_progress(_: Request, exc: DecisionInProgress) -> JSONResponse:
        log.warning(
            "a repeat of %s waited too long for its outcome", exc.correlation_id
        )
        return _error(
            503,
            "decision_in_progress",
            "an identical request with this correlation ID is still being decided; "
            "nothing was run for this one; try again",
        )

    @app.exception_handler(DecisionRecordUnavailable)
    async def decision_record_unavailable(
        _: Request, exc: DecisionRecordUnavailable
    ) -> JSONResponse:
        log.error(
            "action refused because the record of decisions is unavailable: %s", exc
        )
        return _error(
            503,
            "decision_record_unavailable",
            "the action was not evaluated because its correlation ID could not be "
            "recorded; try again",
        )

    @app.exception_handler(AuditUnavailable)
    async def audit_unavailable(_: Request, exc: AuditUnavailable) -> JSONResponse:
        log.error("action refused because the audit trail is unavailable: %s", exc)
        return _error(
            503,
            "audit_unavailable",
            "the action was not evaluated because it could not be audited; try again",
        )

    @app.get("/healthz", tags=["health"])
    def healthz() -> dict[str, str]:
        """Liveness: the process is running."""
        return {"status": "ok"}

    @app.get("/readyz", tags=["health"])
    def readyz() -> JSONResponse:
        """Readiness: the audit trail can be written, the record of decisions can be
        used and the bank policy answers.

        Answers HTTP 503 while any of them is unavailable, because every action would
        be refused or blocked until it is back. The risk engine is reported but does
        not decide readiness: without it, read-only lookups still go ahead (ADR-018).
        Nor does the explanation service: decisions never wait for it (ADR-019).
        Nor does the approval service: without it, an action that needs a person
        is blocked instead of held (ADR-020).
        """
        audit_ready = sink_ready(audit)
        decisions_ready = record.ready()
        policy_ready = _policy_ready(policy)
        risk_ready = _risk_ready(risk)
        explanations_ready = _explanations_ready(explainer)
        approvals_state = _approvals_state(approvals)
        ready = audit_ready and decisions_ready and policy_ready
        return JSONResponse(
            status_code=200 if ready else 503,
            content={
                "status": "ready" if ready else "not_ready",
                "audit": "ready" if audit_ready else "unavailable",
                "decisions": "ready" if decisions_ready else "unavailable",
                "policy": "ready" if policy_ready else "unavailable",
                "risk": "ready" if risk_ready else "unavailable",
                "explanations": "ready" if explanations_ready else "unavailable",
                "approvals": approvals_state,
                "agents": len(agents),
                "tools": len(tools),
                "checks": [check.name for check in orchestrator.checks],
            },
        )

    @app.post(
        "/v1/actions/evaluate",
        tags=["actions"],
        response_model=ActionOutcome,
        openapi_extra=_EVALUATE_DOCS,
        responses={
            400: {"description": "The body is not a JSON object"},
            401: {"description": "The agent key is missing or wrong"},
            409: {"description": "The correlation ID was used for a different request"},
            413: {"description": "The body is larger than 64 KB"},
            503: {
                "description": "The audit trail or the record of decisions is "
                "unavailable, or an identical request is still being decided; "
                "nothing was run"
            },
        },
    )
    async def evaluate(request: Request) -> JSONResponse:
        """Decide on one proposed action and, if it is allowed, run it at the bank.

        Every action that can be read gets a decision, including a malformed one, which
        is blocked. The response holds the decision and, for ALLOW, the bank's result.
        """
        agent_id = _authenticate(
            request.headers.get("Authorization"), settings.agent_keys
        )
        _check_length(request.headers.get("Content-Length"))
        body = _read_body(await request.body())
        if sent := sent_correlation_id(body):
            # Here too, for the lines written when the action cannot be decided.
            about(sent)
        evaluation = await run_in_threadpool(
            gateway.evaluate,
            body,
            agent_id=agent_id,
            session_token=request.headers.get(SESSION_HEADER),
        )
        about(evaluation.correlation_id)
        headers = {CORRELATION_HEADER: evaluation.correlation_id}
        if evaluation.replayed:
            headers[REPLAY_HEADER] = "true"
        return JSONResponse(evaluation.outcome.model_dump(mode="json"), headers=headers)

    @app.exception_handler(ControlRefused)
    async def control_refused(_: Request, exc: ControlRefused) -> JSONResponse:
        headers = {"WWW-Authenticate": "Bearer"} if exc.status_code == 401 else None
        return _error(exc.status_code, exc.code, exc.message, headers)

    async def change(request: Request, agent_id: str, quarantine: bool) -> JSONResponse:
        member = await run_in_threadpool(
            control.administrator,
            bearer_credentials(request.headers.get("Authorization")),
        )
        _check_length(request.headers.get("Content-Length"))
        body = _read_body(await request.body())
        try:
            reason = ContainmentChange.model_validate(body).reason
        except ValidationError as exc:
            raise GatewayError(
                422,
                "invalid_request",
                "send a reason of 3 to 500 characters and nothing else",
            ) from exc
        act = control.quarantine if quarantine else control.release
        try:
            result = await run_in_threadpool(act, agent_id, by=member, reason=reason)
        except AuditUnavailable as exc:
            log.error("an agent's status was not changed: %s", exc)
            return _error(
                503,
                "audit_unavailable",
                "nothing was changed because it could not be audited; try again",
            )
        return JSONResponse(
            result.model_dump(mode="json"),
            headers={CORRELATION_HEADER: result.correlation_id},
        )

    @app.post(
        "/v1/agents/{agent_id}/quarantine",
        tags=["agents"],
        response_model=ContainmentResult,
        openapi_extra=_CHANGE_DOCS,
        responses=_CHANGE_RESPONSES
        | {409: {"description": "The agent is already quarantined"}},
    )
    async def quarantine(request: Request, agent_id: str) -> JSONResponse:
        """The kill switch: quarantine the agent at once (IRS-3.2).

        Every gateway refuses its actions from the next one on, and a critical
        incident is opened. Administrators only.
        """
        return await change(request, agent_id, quarantine=True)

    @app.post(
        "/v1/agents/{agent_id}/release",
        tags=["agents"],
        response_model=ContainmentResult,
        openapi_extra=_CHANGE_DOCS,
        responses=_CHANGE_RESPONSES
        | {409: {"description": "The agent is not quarantined"}},
    )
    async def release(request: Request, agent_id: str) -> JSONResponse:
        """Release a quarantined agent and close its quarantine incidents (IRS-6.1).

        Its count of blocked actions starts again. Administrators only.
        """
        return await change(request, agent_id, quarantine=False)

    _document_request(app)
    return app


_EVALUATE_DOCS: dict[str, Any] = {
    "requestBody": {
        "required": True,
        "content": {
            "application/json": {
                "schema": {"$ref": "#/components/schemas/ProtectedActionRequest"}
            }
        },
    },
    "parameters": [
        {
            "name": SESSION_HEADER,
            "in": "header",
            "required": False,
            "description": "Signed customer session token. Without one the action is blocked.",
            "schema": {"type": "string"},
        }
    ],
    "security": [{"AgentKey": []}],
}


_CHANGE_DOCS: dict[str, Any] = {
    "requestBody": {
        "required": True,
        "content": {
            "application/json": {
                "schema": {"$ref": "#/components/schemas/ContainmentChange"}
            }
        },
    },
    "security": [{"StaffToken": []}],
}
_CHANGE_RESPONSES: dict[int | str, dict[str, Any]] = {
    400: {"description": "The body is not a JSON object"},
    401: {"description": "The staff token is missing or not valid"},
    403: {"description": "The member of staff is not an active administrator"},
    404: {"description": "There is no registered agent with this ID"},
    422: {"description": "The reason is missing, too short or too long"},
    503: {"description": "The approval service or the audit trail is unavailable"},
}


def _document_request(app: FastAPI) -> None:
    """Add the request schema and the agent key scheme to /docs.

    The endpoint reads its body itself, so that a malformed action is still decided
    and audited instead of being turned away by the framework, which means FastAPI
    cannot describe the body on its own.
    """
    build = app.openapi

    def openapi() -> dict[str, Any]:
        if app.openapi_schema is None:
            schema = build()
            request_schema = ProtectedActionRequest.model_json_schema(
                ref_template="#/components/schemas/{model}"
            )
            components = schema.setdefault("components", {})
            schemas = components.setdefault("schemas", {})
            for name, definition in request_schema.pop("$defs", {}).items():
                schemas.setdefault(name, definition)
            schemas["ProtectedActionRequest"] = request_schema
            schemas["ContainmentChange"] = ContainmentChange.model_json_schema()
            components["securitySchemes"] = {
                "AgentKey": {
                    "type": "http",
                    "scheme": "bearer",
                    "description": "The agent's API key from AGENT_KEYS",
                },
                "StaffToken": {
                    "type": "http",
                    "scheme": "bearer",
                    "description": "An administrator's token from the approval "
                    "service's POST /v1/staff/sign-in",
                },
            }
        return app.openapi_schema

    app.openapi = openapi  # type: ignore[method-assign]


def _policy_ready(policy: PolicyEngine) -> bool:
    try:
        return bool(policy.ready())
    except Exception:
        log.exception("the bank policy readiness check failed")
        return False


def _risk_ready(risk: RiskEngine) -> bool:
    try:
        return bool(risk.ready())
    except Exception:
        log.exception("the risk engine readiness check failed")
        return False


def _approvals_state(approvals: ApprovalRequester | None) -> str:
    if approvals is None:
        return "not_configured"
    ready = getattr(approvals, "ready", None)
    if not callable(ready):
        return "ready"
    try:
        return "ready" if ready() else "unavailable"
    except Exception:
        log.exception("the approval service readiness check failed")
        return "unavailable"


def _explanations_ready(explainer: ExplanationService) -> bool:
    try:
        return bool(explainer.ready())
    except Exception:
        log.exception("the explanation service readiness check failed")
        return False


def _authenticate(authorization: str | None, keyring: AgentKeyring) -> str:
    presented = bearer_credentials(authorization)
    challenge = {"WWW-Authenticate": "Bearer"}
    if presented is None:
        raise GatewayError(
            401, "missing_agent_key", "an agent API key is required", challenge
        )
    agent_id = keyring.authenticate(presented)
    if agent_id is None:
        log.warning("refused a request with an unknown agent key")
        raise GatewayError(
            401, "invalid_agent_key", "the agent API key is not valid", challenge
        )
    return agent_id


def _check_length(content_length: str | None) -> None:
    if (
        content_length
        and content_length.isdigit()
        and int(content_length) > MAX_BODY_BYTES
    ):
        _too_large()


def _read_body(raw: bytes) -> dict[str, Any]:
    if len(raw) > MAX_BODY_BYTES:
        _too_large()
    try:
        body = json.loads(raw, parse_constant=_reject_constant)
    except (ValueError, RecursionError) as exc:
        raise GatewayError(
            400, "invalid_json", "the request body must be JSON"
        ) from exc
    if not isinstance(body, dict):
        raise GatewayError(
            400, "invalid_json", "the request body must be a JSON object"
        )
    return body


def _reject_constant(name: str) -> NoReturn:
    raise ValueError(f"{name} is not valid JSON")


def _too_large() -> NoReturn:
    raise GatewayError(413, "body_too_large", "the request body is larger than 64 KB")


def _error(
    status_code: int, code: str, message: str, headers: dict[str, str] | None = None
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message}},
        headers=headers,
    )
