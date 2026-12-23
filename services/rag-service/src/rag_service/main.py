"""HTTP interface of the explanation service (US-06a.3).

POST /v1/explain takes a decision the gateway has already made and enforced, as an
ExplainRequest, and answers with an Explanation: a plain-English reason citing the
policy sections retrieved for it, or the fixed fallback. It answers every valid
request with an explanation, even when the language model or the policy search is
down, so the caller never has to handle a missing one (ADR-004, ADR-019). A body
that is not a decision to explain is refused with 400, 413 or 422, in the same form
as the risk engine's errors.

POST /v1/explain needs RAG_SERVICE_KEY in X-Service-Key, which only the gateway holds:
on Render every service has a public address, and this one holds the language model
provider's key (US-11a, ADR-009). The health checks need no key.

Run with:  uvicorn rag_service.main:create_app --factory --port 8003
"""

import hashlib
import hmac
import logging
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Annotated, Any, NoReturn
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyHeader
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from rag_service import __version__, corpus
from rag_service.config import Settings
from rag_service.embeddings import Embedder, get_embedder
from rag_service.explain import Explainer
from rag_service.index import MemoryIndex, PgVectorIndex, VectorIndex
from rag_service.llm import GROQ_BASE_URL, ChatModel, MockChat, OpenAICompatibleChat
from rag_service.retrieval import Retriever
from sentinel_contracts import ExplainRequest, Explanation
from sentinel_telemetry import about, start

NOT_CONFIGURED = "not_configured"
MAX_BODY_BYTES = 64 * 1024
"""Several times the largest ExplainRequest: a summary and ten findings of 300
characters each."""
MAX_ERRORS_SHOWN = 3
SERVICE_KEY_HEADER = "X-Service-Key"

log = logging.getLogger("rag_service")

_service_key = APIKeyHeader(
    name=SERVICE_KEY_HEADER,
    auto_error=False,
    scheme_name="ServiceKey",
    description="RAG_SERVICE_KEY, held only by the gateway",
)


class RequestError(Exception):
    """A request the service refuses. Answered as the risk engine answers them."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


def create_app(
    settings: Settings | None = None,
    *,
    embedder: Embedder | None = None,
    index: VectorIndex | None = None,
    chat: ChatModel | None = None,
    clock: Callable[[], float] = time.time,
) -> FastAPI:
    """Build the explanation service. Checks the service key and reads and checks
    the policy documents first, so a missing or short RAG_SERVICE_KEY or a document
    out of format stops the service from starting at all. Without ``chat``, the
    language model comes from the settings."""
    # Before anything else, so every line the service logs is JSON.
    telemetry = start("rag-service", __version__)
    settings = settings or Settings.from_env()
    key_digest = _digest(settings.require_service_key())
    policies = corpus.load(settings.policy_dir)
    key = corpus.answer_key(settings.policy_dir)
    embedder = embedder or get_embedder(
        settings.embedding_model, settings.model_cache_dir, settings.embedding_threads
    )
    owns_index = index is None
    if index is None:
        index = (
            PgVectorIndex.connect(settings.database_url, policies, embedder)
            if settings.database_url
            else MemoryIndex(policies, embedder)
        )
    model = chat if chat is not None else chat_model(settings)
    explainer = Explainer(
        policies,
        key,
        Retriever(policies, embedder, index, top_k=settings.top_k),
        model,
        clock=clock,
    )
    index_kind = "pgvector" if isinstance(index, PgVectorIndex) else "memory"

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

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        if owns_index:
            index.close()

    app = FastAPI(
        title="AgentSentinel explanation service",
        version=__version__,
        description=(
            "Explains a decision after it is made, citing the bank policy sections it "
            "retrieved. An explanation never changes the decision."
        ),
        lifespan=lifespan,
        telemetry=telemetry,
    )

    @app.get("/healthz", tags=["health"])
    def healthz() -> dict[str, str]:
        """Liveness: the process is running."""
        return {"status": "ok"}

    @app.get("/readyz", tags=["health"])
    def readyz() -> JSONResponse:
        """Readiness: the stored policy sections are the packaged ones. The language
        model is reported but not required: without it the fallback is used."""
        ready = index.ready()
        body: dict[str, Any] = {
            "status": "ready" if ready else "not_ready",
            "corpus_sha256": policies.sha256,
            "sections": len(policies.citable),
            "embedding_model": embedder.name,
            "index": index_kind,
            "llm": model.name if model is not None else NOT_CONFIGURED,
        }
        return JSONResponse(body, status_code=200 if ready else 503)

    @app.exception_handler(RequestError)
    async def request_error(_: Request, exc: RequestError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": exc.code, "message": exc.message}},
        )

    @app.post(
        "/v1/explain",
        tags=["explain"],
        response_model=Explanation,
        openapi_extra=_request_body(app),
        dependencies=[Depends(gateway)],
        responses={
            400: {"description": "The body is not JSON"},
            401: {"description": "The service key is missing or wrong"},
            413: {"description": "The body is larger than 64 KB"},
            422: {"description": "The body is not a decision to explain"},
        },
    )
    async def explain(request: Request) -> JSONResponse:
        """Explain one decision. Allowed actions within policy are not explained."""
        explain_request = _parse(await _read_body(request))
        about(explain_request.correlation_id)
        explanation = await run_in_threadpool(explainer.explain, explain_request)
        return JSONResponse(explanation.model_dump(mode="json"))

    return app


def _digest(secret: str) -> bytes:
    return hashlib.sha256(secret.encode("utf-8")).digest()


def chat_model(settings: Settings) -> ChatModel | None:
    """The configured language model, or None when no provider key is set. The
    provider is recorded as groq for Groq's API and by its host name otherwise."""
    if settings.llm_provider == "mock":
        return MockChat()
    if not settings.groq_api_key:
        log.warning("GROQ_API_KEY is not set, so every explanation uses the fallback")
        return None
    base_url = settings.llm_base_url.rstrip("/")
    return OpenAICompatibleChat(
        api_key=settings.groq_api_key,
        base_url=base_url,
        model=settings.llm_model,
        provider="groq"
        if base_url == GROQ_BASE_URL
        else urlsplit(base_url).hostname or "provider",
        timeout_seconds=settings.llm_timeout_seconds,
        max_tokens=settings.llm_max_tokens,
        reasoning_effort=settings.llm_reasoning_effort,
    )


def _request_body(app: FastAPI) -> dict[str, Any]:
    """Describe the ExplainRequest body in /docs.

    The endpoint reads its body itself, to limit its size before parsing, so FastAPI
    cannot describe it on its own. The schema's definitions are added to the
    document's components when it is first built.
    """
    schema = ExplainRequest.model_json_schema(
        ref_template="#/components/schemas/{model}"
    )
    definitions = schema.pop("$defs", {})
    build = app.openapi

    def openapi() -> dict[str, Any]:
        if app.openapi_schema is None:
            document = build()
            schemas = document.setdefault("components", {}).setdefault("schemas", {})
            for name, definition in {**definitions, "ExplainRequest": schema}.items():
                schemas.setdefault(name, definition)
        return app.openapi_schema

    app.openapi = openapi  # type: ignore[method-assign]
    return {
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {
                    "schema": {"$ref": "#/components/schemas/ExplainRequest"}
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


def _parse(raw: bytes) -> ExplainRequest:
    try:
        return ExplainRequest.model_validate_json(raw)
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


def _too_large() -> NoReturn:
    raise RequestError(413, "body_too_large", "the request body is larger than 64 KB")
