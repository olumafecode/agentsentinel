"""HTTP interface of the approval service (US-03, ADR-020).

Two kinds of caller use it:

- The gateway, with APPROVAL_SERVICE_KEY in X-Service-Key. It sends each action it
  holds (POST /v1/held), collects the settled ones (GET /v1/held/settled), and says
  what it did with each (POST /v1/held/{approval_id}/closure).
- Members of staff, with the token they get by signing in (POST /v1/staff/sign-in)
  in ``Authorization: Bearer``. What each may do depends on their roles: approval
  makers review held refunds, approval checkers decide, analysts watch and download
  reports, administrators manage staff and the lapse time and see every detail, and
  auditors see every detail, the staff list and the change log and set the lapse
  time, but decide nothing and change no one's account (ADR-023).

Every refusal has the same form as the other services' errors, and a body larger
than 64 KB is refused before it is read.

Run with:  uvicorn approval_service.main:create_app --factory --port 8004
"""

import hashlib
import hmac
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, MutableMapping
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer
from starlette.exceptions import HTTPException as StarletteHTTPException

from approval_service import __version__
from approval_service.accounts import StaffAccounts
from approval_service.config import Settings
from approval_service.desk import ApprovalDesk
from approval_service.errors import ServiceError, StoreUnavailable
from approval_service.postgres import PostgresStore
from approval_service.staff import seed
from approval_service.store import Clock, MemoryStore, RequestQuery, Store, utc_now
from sentinel_contracts import (
    AdminChange,
    ApprovalClosure,
    ApprovalDetail,
    ApprovalKind,
    ApprovalRequest,
    ApprovalSettings,
    ApprovalStatus,
    ApprovalTicket,
    CheckerReview,
    HeldAction,
    LapseSetting,
    MakerReview,
    NewStaffMember,
    SettledApproval,
    SignedIn,
    SignIn,
    StaffChange,
    StaffMember,
)
from sentinel_telemetry import start

SERVICE_KEY_HEADER = "X-Service-Key"
MAX_BODY_BYTES = 64 * 1024
MAX_ERRORS_SHOWN = 3
SETTLED_PATH = "/v1/held/settled"
"""Asked by every gateway every few seconds, so it is not traced."""
_HTTP_CODES = {
    404: "not_found",
    405: "method_not_allowed",
    406: "not_acceptable",
    415: "unsupported_media_type",
}

log = logging.getLogger("approval_service")

_service_key = APIKeyHeader(
    name=SERVICE_KEY_HEADER,
    auto_error=False,
    scheme_name="ServiceKey",
    description="APPROVAL_SERVICE_KEY, shared with the gateway",
)
_staff_token = HTTPBearer(
    auto_error=False,
    scheme_name="StaffToken",
    description="The token from POST /v1/staff/sign-in",
)


def create_app(
    settings: Settings | None = None,
    *,
    store: Store | None = None,
    clock: Clock = utc_now,
) -> FastAPI:
    """Build the approval service. Without ``store``, it connects to PostgreSQL when
    APPROVAL_DATABASE_URL is set, and otherwise keeps everything in memory, with the
    seeded staff who have a STAFF_PASSWORD_ setting."""
    # Before anything else, so every line the service logs is JSON.
    telemetry = start("approval-service", __version__, quiet=[SETTLED_PATH])
    settings = settings or Settings.from_env()
    owns_store = store is None
    if store is None:
        if settings.database_url:
            store = PostgresStore.connect(settings.database_url)
        else:
            store = MemoryStore()
            created = seed(
                store, settings.staff_passwords, now=clock(), require_all=False
            )
            log.warning(
                "APPROVAL_DATABASE_URL is not set, so everything is kept in memory "
                "and lost when the service stops; seeded staff: %s",
                ", ".join(created) or "none",
            )
    desk = ApprovalDesk(
        store, default_lapse_minutes=settings.lapse_minutes, clock=clock
    )
    accounts = StaffAccounts(store, token_key=settings.staff_token_key, clock=clock)
    service_digest = _digest(settings.service_key)

    def gateway(
        key: Annotated[str | None, Depends(_service_key)],
    ) -> None:
        if not key:
            raise ServiceError(
                401,
                "missing_service_key",
                f"send the service key in {SERVICE_KEY_HEADER}",
            )
        if not hmac.compare_digest(_digest(key), service_digest):
            log.warning("refused a call with a wrong service key")
            raise ServiceError(
                401, "invalid_service_key", "the service key is not valid"
            )

    def staff(
        credentials: Annotated[
            HTTPAuthorizationCredentials | None, Depends(_staff_token)
        ],
    ) -> StaffMember:
        return accounts.authenticate(credentials.credentials if credentials else None)

    Gateway = Annotated[None, Depends(gateway)]
    Staff = Annotated[StaffMember, Depends(staff)]

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        if owns_store:
            store.close()

    app = FastAPI(
        title="AgentSentinel approval service",
        version=__version__,
        description=(
            "Holds high-impact actions until members of staff approve or reject them. "
            "A held refund is decided in two steps by two people."
        ),
        lifespan=lifespan,
        telemetry=telemetry,
    )
    app.add_middleware(BodyLimit, limit=MAX_BODY_BYTES)
    _add_error_handlers(app)

    @app.get("/healthz", tags=["health"])
    def healthz() -> dict[str, str]:
        """Liveness: the process is running."""
        return {"status": "ok"}

    @app.get("/readyz", tags=["health"])
    def readyz() -> JSONResponse:
        """Readiness: the store answers and has an active administrator."""
        ready = store.ready()
        return JSONResponse(
            {"status": "ready" if ready else "not_ready", "store": store.name},
            status_code=200 if ready else 503,
        )

    # The gateway

    @app.post(
        "/v1/held",
        tags=["gateway"],
        status_code=201,
        response_model=ApprovalTicket,
        responses={
            200: {"description": "The action was already held; its ticket again"},
            409: {"description": "Another held action has this correlation ID"},
        },
    )
    def hold(action: HeldAction, response: Response, _: Gateway) -> ApprovalTicket:
        """Hold an action for a person. Sending the same action again returns the
        same ticket, so the gateway can retry safely."""
        ticket, created = desk.hold(action)
        if not created:
            response.status_code = 200
        return ticket

    @app.get(SETTLED_PATH, tags=["gateway"], response_model=list[SettledApproval])
    def settled(
        _: Gateway, limit: Annotated[int, Query(ge=1, le=100)] = 50
    ) -> list[SettledApproval]:
        """Settled requests the gateway has not acted on yet, oldest first, each with
        the call it holds. Lapsed requests are among them, as expired."""
        return desk.settled(limit)

    @app.post(
        "/v1/held/{approval_id}/closure",
        tags=["gateway"],
        response_model=ApprovalRequest,
        responses={409: {"description": "Not settled, or closed another way"}},
    )
    def close(
        approval_id: str, closure: ApprovalClosure, _: Gateway
    ) -> ApprovalRequest:
        """Record what the gateway did: executed only after an approval, stopped
        otherwise or when the check at payment refused it (RAP-4.3)."""
        return desk.close(approval_id, closure)

    # Signing in

    @app.post(
        "/v1/staff/sign-in",
        tags=["staff"],
        response_model=SignedIn,
        responses={
            401: {"description": "The staff ID or the password is wrong"},
            403: {"description": "The account is disabled"},
            429: {"description": "Locked for 15 minutes after five wrong passwords"},
        },
    )
    def sign_in(credentials: SignIn) -> SignedIn:
        return accounts.sign_in(credentials)

    @app.post("/v1/staff/sign-out", tags=["staff"], status_code=204)
    def sign_out(member: Staff) -> Response:
        """Every token issued to you until now stops working."""
        accounts.sign_out(member)
        return Response(status_code=204)

    @app.get("/v1/staff/me", tags=["staff"], response_model=StaffMember)
    def me(member: Staff) -> StaffMember:
        return member

    # Requests

    @app.get("/v1/approvals", tags=["approvals"], response_model=list[ApprovalDetail])
    def approvals(
        member: Staff,
        status: Annotated[list[ApprovalStatus] | None, Query()] = None,
        kind: ApprovalKind | None = None,
        order: Literal["newest", "oldest"] = "newest",
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
    ) -> list[ApprovalDetail]:
        """Requests with who each one waits for. Repeat status to ask for several."""
        query = RequestQuery(
            statuses=frozenset(status) if status else None,
            kind=kind,
            newest_first=order == "newest",
            limit=limit,
        )
        return desk.queue(member, query)

    @app.get(
        "/v1/approvals/{approval_id}", tags=["approvals"], response_model=ApprovalDetail
    )
    def approval(approval_id: str, member: Staff) -> ApprovalDetail:
        return desk.detail(member, approval_id)

    @app.post(
        "/v1/approvals/{approval_id}/review",
        tags=["approvals"],
        response_model=ApprovalDetail,
        responses={409: {"description": "The request is not waiting for a maker"}},
    )
    def review(approval_id: str, step: MakerReview, member: Staff) -> ApprovalDetail:
        """An approval maker's review of a held refund: proceed passes it to an
        approval checker; decline ends it."""
        return desk.review(member, approval_id, step)

    @app.post(
        "/v1/approvals/{approval_id}/decision",
        tags=["approvals"],
        response_model=ApprovalDetail,
        responses={
            403: {"description": "You reviewed this refund as its maker"},
            409: {"description": "The request is not waiting for a checker"},
        },
    )
    def decision(
        approval_id: str, step: CheckerReview, member: Staff
    ) -> ApprovalDetail:
        """An approval checker's decision: approve or reject."""
        return desk.decide(member, approval_id, step)

    @app.get(
        "/v1/reports/approvals.csv",
        tags=["reports"],
        response_class=Response,
        responses={200: {"content": {"text/csv": {}}}},
    )
    def report(
        member: Staff,
        status: Annotated[list[ApprovalStatus] | None, Query()] = None,
        kind: ApprovalKind | None = None,
        created_from: date | None = None,
        created_to: date | None = None,
    ) -> Response:
        """Every matching request, oldest first, as CSV. The dates are UTC days and
        both are included."""
        if created_from and created_to and created_from > created_to:
            raise ServiceError(
                422, "invalid_request", "created_from is later than created_to"
            )
        query = RequestQuery(
            statuses=frozenset(status) if status else None,
            kind=kind,
            created_from=_start_of(created_from) if created_from else None,
            created_before=_start_of(created_to + timedelta(days=1))
            if created_to
            else None,
        )
        body = desk.report(member, query)
        stamp = clock().astimezone(UTC).strftime("%Y%m%d-%H%M%S")
        return Response(
            body,
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="approvals-{stamp}.csv"'
            },
        )

    # Administration

    @app.get("/v1/staff", tags=["administration"], response_model=list[StaffMember])
    def staff_list(member: Staff) -> list[StaffMember]:
        """Every member of staff, for administrators and auditors."""
        return accounts.members(member)

    @app.post(
        "/v1/staff",
        tags=["administration"],
        status_code=201,
        response_model=StaffMember,
        responses={409: {"description": "The staff ID is taken"}},
    )
    def create_staff(new: NewStaffMember, member: Staff) -> StaffMember:
        return accounts.create(member, new)

    @app.patch(
        "/v1/staff/{staff_id}",
        tags=["administration"],
        response_model=StaffMember,
        responses={403: {"description": "Your own account, or not an administrator"}},
    )
    def change_staff(staff_id: str, change: StaffChange, member: Staff) -> StaffMember:
        """Change someone's roles, or disable or enable their account."""
        return accounts.change(member, staff_id, change)

    @app.get("/v1/settings", tags=["administration"], response_model=ApprovalSettings)
    def settings_view(member: Staff) -> ApprovalSettings:
        """How long a held action waits for a decision before it lapses."""
        return desk.lapse_setting(member)

    @app.put("/v1/settings", tags=["administration"], response_model=ApprovalSettings)
    def settings_change(setting: LapseSetting, member: Staff) -> ApprovalSettings:
        """Set the lapse time, from 1 to 1440 minutes, as an administrator or an
        auditor. It applies to actions held from now on (RAP-4.4)."""
        return desk.set_lapse(member, setting)

    @app.get(
        "/v1/admin-changes", tags=["administration"], response_model=list[AdminChange]
    )
    def admin_changes(
        member: Staff, limit: Annotated[int, Query(ge=1, le=1000)] = 200
    ) -> list[AdminChange]:
        """Every change to staff and to the lapse time, newest first, for
        administrators and auditors."""
        return accounts.changes(member, limit)

    return app


class BodyLimit:
    """Refuse a request body larger than ``limit`` bytes with 413, before the
    endpoint reads it, whether or not the client sent Content-Length."""

    def __init__(self, app: Any, limit: int) -> None:
        self.app = app
        self.limit = limit

    async def __call__(
        self,
        scope: MutableMapping[str, Any],
        receive: Callable[[], Awaitable[MutableMapping[str, Any]]],
        send: Callable[[MutableMapping[str, Any]], Awaitable[None]],
    ) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        length = dict(scope.get("headers", [])).get(b"content-length", b"")
        if length.isdigit() and int(length) > self.limit:
            await _too_large()(scope, receive, send)
            return
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body += message.get("body", b"")
            if len(body) > self.limit:
                await _too_large()(scope, receive, send)
                return
            if not message.get("more_body", False):
                break
        sent = False

        async def replay() -> MutableMapping[str, Any]:
            nonlocal sent
            if sent:
                return await receive()
            sent = True
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        await self.app(scope, replay, send)


def _add_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ServiceError)
    async def service_error(_: Request, exc: ServiceError) -> JSONResponse:
        return _error(exc.status_code, exc.code, exc.message, exc.headers)

    @app.exception_handler(StoreUnavailable)
    async def store_unavailable(_: Request, exc: StoreUnavailable) -> JSONResponse:
        log.error("the approval store is not available: %s", exc.__cause__)
        return _error(503, "store_unavailable", "the approval store is not available")

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_: Request, exc: RequestValidationError) -> JSONResponse:
        errors = exc.errors()
        if any(error.get("type") == "json_invalid" for error in errors):
            return _error(400, "invalid_json", "the request body must be JSON")
        shown = "; ".join(_describe(error) for error in errors[:MAX_ERRORS_SHOWN])
        more = len(errors) - MAX_ERRORS_SHOWN
        if more > 0:
            shown += f"; and {more} more"
        return _error(422, "invalid_request", shown)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        return _error(
            exc.status_code,
            _HTTP_CODES.get(exc.status_code, "http_error"),
            str(exc.detail),
            exc.headers,
        )


def _describe(error: dict[str, Any]) -> str:
    location = [str(part) for part in error.get("loc", ())]
    if location and location[0] in ("body", "query", "path", "header"):
        location = location[1:] or location[:1]
    return f"{'.'.join(location) or 'body'}: {error.get('msg', 'is not valid')}"


def _error(
    status_code: int,
    code: str,
    message: str,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message}},
        headers=headers,
    )


def _too_large() -> JSONResponse:
    return _error(413, "body_too_large", "the request body is larger than 64 KB")


def _digest(secret: str) -> bytes:
    return hashlib.sha256(secret.encode("utf-8")).digest()


def _start_of(day: date) -> datetime:
    return datetime.combine(day, time.min, tzinfo=UTC)
