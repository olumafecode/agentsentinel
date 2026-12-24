"""The dashboard: web screens for staff (US-03 #183 first; ADR-022).

Pages are rendered on the server and use no scripts. The dashboard signs staff in
through the approval service and keeps their token in a cookie; every page asks the
approval service, with that token, who they are and what they may see, so a role
change or a disabled account takes effect on the next click.

- Approvals: the queue, and each request with everything an approver needs to
  decide (RAP-4.2), with the maker's and the checker's forms.
- Reports: the CSV download, for analysts, administrators and auditors.
- Lapse time: for everyone to read, and administrators and auditors to change.
- Staff, change log and audit trail: administrators manage staff; auditors read all
  three and change nobody (US-35, ADR-023).
- Incidents: every member of staff sees the open critical incidents at the top of
  every page, and each incident's own page (US-05.4, ADR-024).
- Timelines: an action's audit events as steps in order, as JSON for auditors,
  administrators and analysts, with numbers masked for analysts (US-06b, ADR-025).
- Overview: the security dashboard for analysts, administrators and auditors, with
  what needs attention (approvals waiting and open critical incidents), each agent's
  status, and the gateway's decisions with their reasons and risk scores, refreshed
  only when the user asks (US-22, ADR-009).

The roles each page needs mirror the approval service's, which decides in the end:
a page shown to the wrong role would still be refused there.

Run with:  uvicorn dashboard.main:create_app --factory --port 8005
"""

import json
import logging
import re
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from importlib.resources import files
from typing import Any
from urllib.parse import urlencode

import httpx2
import jinja2
from fastapi import FastAPI, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException

from dashboard import __version__, wording
from dashboard.audit import (
    EVENT_TYPES,
    AuditReader,
    AuditUnavailable,
    IncidentRow,
    PostgresAuditReader,
)
from dashboard.config import Settings
from dashboard.health import ServiceHealth
from dashboard.policy import load_policy
from dashboard.security import (
    SESSION_COOKIE,
    SIGN_IN_COOKIE,
    FormRefused,
    SecurityHeaders,
    first,
    form_token,
    new_sign_in_token,
    read_form,
    same,
)
from dashboard.staff_api import ApiError, ApiUnavailable, StaffApi
from dashboard.story import tell
from sentinel_contracts import (
    ApprovalDetail,
    RiskBand,
    StaffMember,
    Timeline,
    build_timeline,
)
from sentinel_contracts.timeline import MAX_STEPS
from sentinel_telemetry import start
from sentinel_telemetry.readiness import Dependency, all_ready

SOURCE = "https://github.com/olumafecode/agentsentinel"
"""Where the footer's build links to."""
ROLES = tuple(wording.ROLE)
REPORT_ROLES = ("analyst", "administrator", "auditor")
RECORD_ROLES = ("administrator", "auditor")
"""May open the staff list, the change log and the audit trail."""
LAPSE_ROLES = ("administrator", "auditor")
FULL_NUMBER_ROLES = ("administrator", "auditor")
"""See account, transaction and dispute numbers in full."""
TIMELINE_ROLES = ("analyst", "administrator", "auditor")
"""May open an action's timeline (US-06b, ADR-025)."""
OVERVIEW_ROLES = ("analyst", "administrator", "auditor")
"""May open the security overview and its decision feed (US-22)."""
RISK_BANDS = tuple(band.value for band in RiskBand)
OPEN = ("pending_review", "pending_approval")
SETTLED = ("approved", "rejected", "expired")
VIEWS = {
    "mine": "Waiting for you",
    "open": "Open",
    "settled": "Settled",
    "all": "All",
}
AUDIT_PAGE = 50
FEED_PAGE = 50
"""Decisions on the overview at a time; older ones are a link away."""
WAITING_SHOWN = 5
"""Approvals waiting that the overview lists, those lapsing soonest first."""
INCIDENT_PAGE = 100
ALERTS_SHOWN = 5
"""Open critical incidents listed at the top of every page; the rest are a link away."""
APPROVAL_ID = re.compile(r"APR-\d{6}")
INCIDENT_ID = re.compile(r"INC-\d{6}")
CORRELATION_ID = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
)
STAFF_ID = re.compile(r"USR[A-Z]{2,5}\d{3}")
SECTIONS = {
    "approvals.html": "approvals",
    "approval.html": "approvals",
    "reports.html": "reports",
    "settings.html": "settings",
    "staff.html": "staff",
    "changes.html": "changes",
    "audit.html": "audit",
    "incidents.html": "incidents",
    "incident.html": "incidents",
    "timelines.html": "timelines",
    "timeline.html": "timelines",
    "overview.html": "overview",
}
"""Which menu entry each page belongs to."""
NOTICES = {
    "review": "Your review was recorded.",
    "decision": "Your decision was recorded.",
    "created": "The member of staff was created.",
    "changed": "The change was saved.",
    "lapse": "The lapse time was saved. It applies to actions held from now on.",
}

FORM_PROBLEMS = {
    "step": "Choose a decision and write a reason of 3 to 500 characters.",
    "report": "Enter the days as YYYY-MM-DD, with the first day no later than the last.",
    "staff": (
        "Check the form: a staff ID such as USRRAPP003, a name of 2 to 80 characters,"
        " at least one role and a first password of 12 to 200 characters."
    ),
    "lapse": "Enter the lapse time as a whole number of minutes, from 1 to 1440.",
    "change": "Choose the roles to give, or enable or disable the account.",
}
"""What to say when the approval service finds a form's values invalid: its own
message names fields as the API does, which is not how the screens name them."""

log = logging.getLogger("dashboard")


class SignInNeeded(Exception):
    """No valid sign-in: the visitor goes to the sign-in page."""

    def __init__(self, ended: bool = False) -> None:
        super().__init__("sign in")
        self.ended = ended


class Forbidden(Exception):
    """The signed-in member of staff's roles do not include the page's."""

    def __init__(self, current: "Visit") -> None:
        super().__init__("forbidden")
        self.visit = current


@dataclass(frozen=True)
class Visit:
    """Who is signed in for this request, as the approval service says now."""

    token: str
    member: StaffMember
    form_token: str

    def has(self, *roles: str) -> bool:
        return any(role in {r.value for r in self.member.roles} for role in roles)

    @property
    def admin(self) -> bool:
        """May create staff, change their roles and disable or enable them."""
        return self.has("administrator")

    @property
    def reports(self) -> bool:
        return self.has(*REPORT_ROLES)

    @property
    def records(self) -> bool:
        return self.has(*RECORD_ROLES)

    @property
    def sets_lapse(self) -> bool:
        return self.has(*LAPSE_ROLES)

    @property
    def full_numbers(self) -> bool:
        return self.has(*FULL_NUMBER_ROLES)

    @property
    def timelines(self) -> bool:
        return self.has(*TIMELINE_ROLES)

    @property
    def overview(self) -> bool:
        return self.has(*OVERVIEW_ROLES)


def create_app(
    settings: Settings | None = None,
    *,
    api: StaffApi | None = None,
    api_client: httpx2.Client | None = None,
    audit: AuditReader | None = None,
    health_client: httpx2.Client | None = None,
) -> FastAPI:
    """Build the dashboard. ``api_client`` is an HTTP client for the approval
    service, such as a test client; ``audit`` replaces the audit trail reader that
    AUDIT_READER_DATABASE_URL would give; ``health_client`` is the HTTP client the
    service health panel asks the services with."""
    # Before anything else, so every line the service logs is JSON.
    telemetry = start("dashboard", __version__, quiet=["/static/style.css"])
    settings = settings or Settings.from_env()
    owns_api = api is None
    api = api or StaffApi(
        settings.approval_service_url,
        timeout_seconds=settings.timeout_seconds,
        client=api_client,
    )
    owns_audit = audit is None
    if audit is None and settings.audit_database_url:
        audit = PostgresAuditReader.connect(settings.audit_database_url)
    policy = load_policy(settings.policy_dir)
    health = ServiceHealth(
        {
            **settings.service_urls,
            "APPROVAL_SERVICE_URL": settings.approval_service_url,
        },
        client=health_client,
    )
    signs_in = Dependency("the approval service", api.ready)
    trail = Dependency("the audit trail", audit.ready) if audit is not None else None
    templates = Jinja2Templates(env=_environment(settings.build_sha))

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        health.close()
        if owns_api:
            api.close()
        if owns_audit and audit is not None:
            audit.close()

    app = FastAPI(
        title="AgentSentinel dashboard",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
        telemetry=telemetry,
    )
    app.add_middleware(SecurityHeaders)
    app.mount(
        "/static",
        StaticFiles(directory=str(files("dashboard").joinpath("static"))),
        name="static",
    )

    def visit(request: Request) -> Visit:
        token = request.cookies.get(SESSION_COOKIE)
        if not token:
            raise SignInNeeded()
        try:
            member = api.me(token)
        except ApiError as exc:
            raise SignInNeeded(ended=True) from exc
        return Visit(token, member, form_token(settings.session_key, token))

    def alerts(current: Visit | None) -> tuple[list[IncidentRow], str | None]:
        """The open critical incidents for the top of the page (IRS-4.1)."""
        if current is None or audit is None:
            return [], None
        try:
            found = audit.incidents(
                open_only=True, severity="critical", limit=INCIDENT_PAGE
            )
        except AuditUnavailable:
            return [], (
                "Critical incidents could not be read from the audit trail just now."
            )
        return [shown(row, current) for row in found], None

    def page(
        request: Request,
        template: str,
        current: Visit | None,
        *,
        status_code: int = 200,
        **context: Any,
    ) -> HTMLResponse:
        critical, alerts_error = alerts(current)
        defaults = {
            "visit": current,
            "audit_on": audit is not None,
            "section": SECTIONS.get(template, ""),
            "notice": None,
            "error": None,
            "alerts": critical,
            "alerts_shown": ALERTS_SHOWN,
            "alerts_error": alerts_error,
        }
        return templates.TemplateResponse(
            request, template, {**defaults, **context}, status_code=status_code
        )

    async def checked_form(request: Request, current: Visit) -> dict[str, list[str]]:
        form = await read_form(request)
        if not same(current.form_token, first(form, "form_token")):
            raise FormRefused("the form has expired; open the page again")
        return form

    def known(pattern: re.Pattern[str], value: str) -> str:
        """``value`` if it is a well-formed ID; otherwise the page is not found."""
        if not pattern.fullmatch(value):
            raise StarletteHTTPException(404)
        return value

    def require(current: Visit, *roles: str) -> None:
        if not current.has(*roles):
            raise Forbidden(current)

    @app.exception_handler(SignInNeeded)
    async def sign_in_needed(_: Request, exc: SignInNeeded) -> Response:
        target = "/sign-in?ended=1" if exc.ended else "/sign-in"
        response = RedirectResponse(target, status_code=303)
        response.delete_cookie(SESSION_COOKIE, path="/")
        return response

    def not_for_your_role(request: Request, current: Visit | None) -> Response:
        return page(
            request,
            "error.html",
            current,
            status_code=403,
            title="Not for your role",
            message="Your roles do not include this page. Ask an administrator if you need it.",
        )

    @app.exception_handler(Forbidden)
    async def forbidden(request: Request, exc: Forbidden) -> Response:
        return not_for_your_role(request, exc.visit)

    @app.exception_handler(ApiError)
    async def refused(request: Request, exc: ApiError) -> Response:
        """A refusal no page handles itself: the token stopped working, the roles
        changed, or the request is gone."""
        if exc.status_code == 401:
            return await sign_in_needed(request, SignInNeeded(ended=True))
        if exc.status_code == 403:
            try:
                current: Visit | None = visit(request)
            except (SignInNeeded, ApiUnavailable):
                current = None
            return not_for_your_role(request, current)
        if exc.status_code == 404:
            return await http_error(request, StarletteHTTPException(404))
        return page(
            request,
            "error.html",
            None,
            status_code=exc.status_code,
            title="Request refused",
            message=wording.sentence(exc.message),
        )

    @app.exception_handler(ApiUnavailable)
    async def unavailable(request: Request, exc: ApiUnavailable) -> Response:
        log.warning("the approval service is unavailable: %s", exc)
        tiles = await run_in_threadpool(health.check_all, trail)
        return page(request, "unavailable.html", None, status_code=503, tiles=tiles)

    @app.exception_handler(FormRefused)
    async def form_refused(request: Request, exc: FormRefused) -> Response:
        return page(
            request,
            "error.html",
            None,
            status_code=400,
            title="The form could not be used",
            message=wording.sentence(str(exc)),
        )

    @app.exception_handler(RequestValidationError)
    async def bad_address(request: Request, _: RequestValidationError) -> Response:
        return page(
            request,
            "error.html",
            None,
            status_code=400,
            title="Request refused",
            message="Part of the address is not valid. Go back and try again.",
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> Response:
        title = "Page not found" if exc.status_code == 404 else "Request refused"
        return page(
            request,
            "error.html",
            None,
            status_code=exc.status_code,
            title=title,
            message="Check the address, or go back to the approvals.",
        )

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz", include_in_schema=False)
    def readyz() -> JSONResponse:
        """Ready when the approval service answers. The audit trail is reported but
        not required: without it, only the audit pages and explanations are missing.
        Both are asked at once, for at most a second and a half."""
        approvals, *others = all_ready(
            [signs_in] if trail is None else [signs_in, trail]
        )
        audit_state = "not_configured"
        if others:
            audit_state = "ready" if others[0] else "unavailable"
        return JSONResponse(
            {
                "status": "ready" if approvals else "not_ready",
                "approvals": "ready" if approvals else "unavailable",
                "audit": audit_state,
            },
            status_code=200 if approvals else 503,
        )

    # Signing in and out

    @app.get("/sign-in", response_class=HTMLResponse)
    def sign_in_page(request: Request, ended: int = 0) -> Response:
        if request.cookies.get(SESSION_COOKIE):
            try:
                visit(request)
                return RedirectResponse("/approvals", status_code=303)
            except (SignInNeeded, ApiUnavailable):
                pass
        return _sign_in_form(request, page, settings, ended=bool(ended))

    @app.post("/sign-in", response_class=HTMLResponse)
    async def sign_in(request: Request) -> Response:
        form = await read_form(request)
        if not same(request.cookies.get(SIGN_IN_COOKIE, ""), first(form, "form_token")):
            return _sign_in_form(
                request,
                page,
                settings,
                status_code=400,
                error="The sign-in form had expired. Please try again.",
            )
        staff_id = first(form, "staff_id")
        try:
            signed = api.sign_in(staff_id, (form.get("password") or [""])[0])
        except ApiError as exc:
            return _sign_in_form(
                request,
                page,
                settings,
                status_code=exc.status_code if exc.status_code < 500 else 400,
                error=_sign_in_error(exc),
                staff_id=staff_id,
            )
        response = RedirectResponse("/approvals", status_code=303)
        lifetime = int((signed.expires_at - datetime.now(UTC)).total_seconds())
        response.set_cookie(
            SESSION_COOKIE,
            signed.token,
            max_age=max(lifetime, 0),
            path="/",
            secure=settings.secure_cookies,
            httponly=True,
            samesite="strict",
        )
        response.delete_cookie(SIGN_IN_COOKIE, path="/")
        return response

    @app.post("/sign-out")
    async def sign_out(request: Request) -> Response:
        current = visit(request)
        await checked_form(request, current)
        try:
            api.sign_out(current.token)
        except ApiError:
            pass
        response = RedirectResponse("/sign-in", status_code=303)
        response.delete_cookie(SESSION_COOKIE, path="/")
        return response

    # Approvals

    @app.get("/")
    def home() -> Response:
        return RedirectResponse("/approvals", status_code=303)

    @app.get("/approvals", response_class=HTMLResponse)
    def approvals(request: Request, view: str = "") -> Response:
        current = visit(request)
        approver = current.has("approval_maker", "approval_checker")
        view = view if view in VIEWS else ("mine" if approver else "open")
        if view == "mine":
            found = [
                detail
                for detail in api.approvals(current.token, statuses=OPEN)
                if current.member.staff_id in detail.pending_with
            ]
        else:
            statuses = {"open": OPEN, "settled": SETTLED, "all": ()}[view]
            found = api.approvals(current.token, statuses=statuses)
        return page(
            request,
            "approvals.html",
            current,
            view=view,
            views={k: v for k, v in VIEWS.items() if approver or k != "mine"},
            requests=found,
        )

    @app.get("/approvals/{approval_id}", response_class=HTMLResponse)
    def approval(request: Request, approval_id: str, done: str = "") -> Response:
        current = visit(request)
        known(APPROVAL_ID, approval_id)
        return _approval_page(request, current, approval_id, notice=NOTICES.get(done))

    def _approval_page(
        request: Request,
        current: Visit,
        approval_id: str,
        *,
        notice: str | None = None,
        error: str | None = None,
        status_code: int = 200,
        entered: Mapping[str, str] | None = None,
    ) -> Response:
        detail = api.approval(current.token, approval_id)
        explanations, audit_error = _explanations(audit, detail, masked=detail.masked)
        held = detail.approval
        first_reasons = [code.value for code in detail.reason_codes]
        cited = (
            policy.cited(explanations[0]["evidence"]["evidence_ids"])
            if explanations
            else policy.for_reasons(first_reasons, "HUMAN_REVIEW")
        )
        return page(
            request,
            "approval.html",
            current,
            status_code=status_code,
            detail=detail,
            held=held,
            explanations=explanations,
            audit_error=audit_error,
            sections=cited,
            can_review=current.has("approval_maker")
            and held.status.value == "pending_review",
            can_decide=current.has("approval_checker")
            and held.status.value == "pending_approval"
            and held.maker_id != current.member.staff_id,
            own_review=current.has("approval_checker")
            and held.status.value == "pending_approval"
            and held.maker_id == current.member.staff_id,
            notice=notice,
            error=error,
            entered=entered or {},
        )

    async def _step(request: Request, approval_id: str, kind: str) -> Response:
        current = visit(request)
        known(APPROVAL_ID, approval_id)
        form = await checked_form(request, current)
        decision, comment = first(form, "decision"), first(form, "comment")
        try:
            if kind == "review":
                api.review(current.token, approval_id, decision, comment)
            else:
                api.decide(current.token, approval_id, decision, comment)
        except ApiError as exc:
            return _approval_page(
                request,
                current,
                approval_id,
                error=_problem(exc, FORM_PROBLEMS["step"]),
                status_code=exc.status_code,
                entered={"decision": decision, "comment": comment},
            )
        return RedirectResponse(
            f"/approvals/{approval_id}?done={kind}", status_code=303
        )

    @app.post("/approvals/{approval_id}/review", response_class=HTMLResponse)
    async def review(request: Request, approval_id: str) -> Response:
        return await _step(request, approval_id, "review")

    @app.post("/approvals/{approval_id}/decision", response_class=HTMLResponse)
    async def decide(request: Request, approval_id: str) -> Response:
        return await _step(request, approval_id, "decision")

    # Reports

    @app.get("/reports", response_class=HTMLResponse)
    def reports(request: Request) -> Response:
        current = visit(request)
        require(current, *REPORT_ROLES)
        return page(request, "reports.html", current, entered=_report_form({}))

    @app.get("/reports/approvals.csv")
    def report(request: Request) -> Response:
        current = visit(request)
        require(current, *REPORT_ROLES)
        query = request.query_params
        entered = _report_form(
            {"status": query.getlist("status")}
            | {
                name: query.get(name, "")
                for name in ("kind", "created_from", "created_to")
            }
        )
        params: dict[str, Any] = {"status": entered["status"]}
        for name in ("kind", "created_from", "created_to"):
            if entered[name]:
                params[name] = entered[name]
        try:
            upstream = api.report(current.token, params)
        except ApiError as exc:
            return page(
                request,
                "reports.html",
                current,
                status_code=exc.status_code,
                error=_problem(exc, FORM_PROBLEMS["report"]),
                entered=entered,
            )
        return Response(
            upstream.content,
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": upstream.headers.get(
                    "content-disposition", 'attachment; filename="approvals.csv"'
                )
            },
        )

    # The lapse time

    @app.get("/settings", response_class=HTMLResponse)
    def settings_page(request: Request, done: str = "") -> Response:
        current = visit(request)
        return page(
            request,
            "settings.html",
            current,
            lapse=api.settings(current.token),
            notice=NOTICES.get(done),
        )

    @app.post("/settings", response_class=HTMLResponse)
    async def settings_change(request: Request) -> Response:
        current = visit(request)
        require(current, *LAPSE_ROLES)
        form = await checked_form(request, current)
        minutes = first(form, "lapse_minutes")
        try:
            api.set_lapse(current.token, int(minutes))
        except (ApiError, ValueError) as exc:
            message = (
                _problem(exc, FORM_PROBLEMS["lapse"])
                if isinstance(exc, ApiError)
                else FORM_PROBLEMS["lapse"]
            )
            return page(
                request,
                "settings.html",
                current,
                status_code=getattr(exc, "status_code", 422),
                lapse=api.settings(current.token),
                error=message,
            )
        return RedirectResponse("/settings?done=lapse", status_code=303)

    # Administration

    @app.get("/admin/staff", response_class=HTMLResponse)
    def staff_page(request: Request, done: str = "") -> Response:
        current = visit(request)
        require(current, *RECORD_ROLES)
        return _staff_page(request, current, notice=NOTICES.get(done))

    def _staff_page(
        request: Request,
        current: Visit,
        *,
        notice: str | None = None,
        error: str | None = None,
        status_code: int = 200,
        entered: Mapping[str, Any] | None = None,
    ) -> Response:
        return page(
            request,
            "staff.html",
            current,
            status_code=status_code,
            staff=api.staff(current.token),
            roles=ROLES,
            notice=notice,
            error=error,
            entered=entered or {},
        )

    @app.post("/admin/staff", response_class=HTMLResponse)
    async def create_staff(request: Request) -> Response:
        current = visit(request)
        require(current, "administrator")
        form = await checked_form(request, current)
        entered = {
            "staff_id": first(form, "staff_id").upper(),
            "display_name": first(form, "display_name"),
            "roles": [r for r in form.get("roles", []) if r in ROLES],
        }
        try:
            api.create_staff(
                current.token,
                staff_id=entered["staff_id"],
                display_name=entered["display_name"],
                roles=entered["roles"],
                password=(form.get("password") or [""])[0],
            )
        except ApiError as exc:
            return _staff_page(
                request,
                current,
                error=_problem(exc, FORM_PROBLEMS["staff"]),
                status_code=exc.status_code,
                entered=entered,
            )
        return RedirectResponse("/admin/staff?done=created", status_code=303)

    @app.post("/admin/staff/{staff_id}", response_class=HTMLResponse)
    async def change_staff(request: Request, staff_id: str) -> Response:
        current = visit(request)
        require(current, "administrator")
        known(STAFF_ID, staff_id)
        form = await checked_form(request, current)
        change: dict[str, Any] = {}
        if first(form, "change") == "roles":
            change["roles"] = [r for r in form.get("roles", []) if r in ROLES]
        elif first(form, "change") in ("enable", "disable"):
            change["active"] = first(form, "change") == "enable"
        else:
            raise FormRefused("the form did not say what to change")
        try:
            api.change_staff(current.token, staff_id, change)
        except ApiError as exc:
            return _staff_page(
                request,
                current,
                error=_problem(exc, FORM_PROBLEMS["change"]),
                status_code=exc.status_code,
            )
        return RedirectResponse("/admin/staff?done=changed", status_code=303)

    @app.get("/admin/changes", response_class=HTMLResponse)
    def changes_page(request: Request) -> Response:
        current = visit(request)
        require(current, *RECORD_ROLES)
        return page(
            request, "changes.html", current, changes=api.admin_changes(current.token)
        )

    # Incidents

    @app.get("/incidents", response_class=HTMLResponse)
    def incidents_page(request: Request, view: str = "open") -> Response:
        current = visit(request)
        view = view if view in ("open", "all") else "open"
        context: dict[str, Any] = {"view": view, "incidents": [], "error": None}
        if audit is None:
            context["error"] = (
                "The audit trail is not connected: set AUDIT_READER_DATABASE_URL."
            )
            return page(request, "incidents.html", current, status_code=503, **context)
        try:
            found = audit.incidents(open_only=view == "open", limit=INCIDENT_PAGE)
        except AuditUnavailable:
            context["error"] = (
                "The audit trail could not be read. Try again in a moment."
            )
            return page(request, "incidents.html", current, status_code=503, **context)
        context["incidents"] = [shown(row, current) for row in found]
        return page(request, "incidents.html", current, **context)

    @app.get("/incidents/{incident_id}", response_class=HTMLResponse)
    def incident_page(request: Request, incident_id: str) -> Response:
        current = visit(request)
        known(INCIDENT_ID, incident_id)
        if audit is None:
            return page(
                request,
                "error.html",
                current,
                status_code=503,
                title="The audit trail is not connected",
                message="Set AUDIT_READER_DATABASE_URL to read incidents.",
            )
        try:
            found = audit.incident(incident_id)
        except AuditUnavailable:
            return page(
                request,
                "error.html",
                current,
                status_code=503,
                title="The audit trail is not available",
                message="The incident could not be read. Try again in a moment.",
            )
        if found is None:
            raise StarletteHTTPException(404)
        return page(request, "incident.html", current, row=shown(found, current))

    # Overview

    @app.get("/overview", response_class=HTMLResponse)
    def overview(
        request: Request,
        decision: str = "",
        tool: str = "",
        risk: str = "",
        before: str = "",
    ) -> Response:
        """The security overview: what needs attention, each agent's status, and the
        gateway's decisions, newest first, each with its reason in plain English and
        its risk score, filtered as asked. The page never reloads itself; Refresh
        reads the trail again (US-22, ADR-009)."""
        current = visit(request)
        require(current, *OVERVIEW_ROLES)
        waiting = sorted(
            api.approvals(current.token, statuses=OPEN),
            key=lambda detail: detail.approval.expires_at,
        )
        filters = {
            "decision": decision if decision in wording.VERDICT else "",
            "tool": tool if tool in wording.TOOL else "",
            "risk": risk if risk in RISK_BANDS else "",
        }
        older_than = int(before) if before.isdigit() and len(before) < 16 else None
        context: dict[str, Any] = {
            "tiles": health.check_all(trail),
            "waiting": waiting,
            "waiting_shown": WAITING_SHOWN,
            "agents": [],
            "filters": filters,
            "decisions": [],
            "older": None,
            "paged": older_than is not None,
            "updated": datetime.now(UTC),
            "masked": not current.full_numbers,
            "error": None,
        }
        if audit is None:
            context["error"] = (
                "The audit trail is not connected: set AUDIT_READER_DATABASE_URL."
            )
            return page(request, "overview.html", current, status_code=503, **context)
        try:
            found = audit.decisions(
                decision=filters["decision"] or None,
                tool=filters["tool"] or None,
                risk_band=filters["risk"] or None,
                before=older_than,
                limit=FEED_PAGE + 1,
            )
            agents = audit.agents()
        except AuditUnavailable:
            context["error"] = (
                "The audit trail could not be read. Try again in a moment."
            )
            return page(request, "overview.html", current, status_code=503, **context)
        if len(found) > FEED_PAGE:
            found = found[:FEED_PAGE]
            chosen = {name: value for name, value in filters.items() if value}
            context["older"] = urlencode({**chosen, "before": found[-1].position})
        context["decisions"] = [
            row
            if current.full_numbers or row.summary is None
            else replace(row, summary=wording.mask(row.summary))
            for row in found
        ]
        context["agents"] = [
            row
            if current.full_numbers or row.reason is None
            else replace(row, reason=wording.mask(row.reason))
            for row in agents
        ]
        return page(request, "overview.html", current, **context)

    # Timelines

    def read_timeline(
        audit: AuditReader, correlation_id: str, current: Visit
    ) -> Timeline | None:
        """The action's timeline as this member of staff may see it: numbers masked
        unless their roles show them in full. None when the trail holds no events
        for it; AuditUnavailable when the trail cannot be read."""
        rows = audit.events(correlation_id=correlation_id, limit=MAX_STEPS)
        found = build_timeline(correlation_id, rows)
        if found is None or current.full_numbers:
            return found
        return Timeline.model_validate(_masked(found.model_dump(mode="json")))

    @app.get("/timelines", response_class=HTMLResponse)
    def timelines(request: Request, correlation_id: str = "") -> Response:
        """Open an action's timeline by its correlation ID (US-06b.3)."""
        current = visit(request)
        require(current, *TIMELINE_ROLES)
        wanted = correlation_id.strip().lower()
        if CORRELATION_ID.fullmatch(wanted):
            return RedirectResponse(f"/timelines/{wanted}", status_code=303)
        error = (
            "That is not a correlation ID. One looks like"
            " 42ca70d9-3346-4fab-b95b-e4ab99213f6f."
            if wanted
            else None
        )
        return page(
            request,
            "timelines.html",
            current,
            correlation_id=correlation_id.strip(),
            error=error,
        )

    @app.get("/timelines/{correlation_id}.json")
    def timeline_json(request: Request, correlation_id: str) -> JSONResponse:
        """One action's timeline as JSON, steps in trail order (US-06b.2, ADR-025).

        Errors come back as JSON in the gateway's shape, not as pages, so a script
        that signs in with the dashboard's cookie can read them."""
        try:
            current = visit(request)
        except SignInNeeded:
            return _api_error(401, "sign_in_needed", "Sign in to the dashboard first.")
        except ApiUnavailable:
            return _api_error(
                503,
                "approvals_unavailable",
                "The approval service could not say who is signed in. Try again.",
            )
        if not current.timelines:
            return _api_error(
                403,
                "not_for_your_role",
                "Timelines are for auditors, administrators and analysts.",
            )
        correlation_id = correlation_id.lower()
        if not CORRELATION_ID.fullmatch(correlation_id):
            return _api_error(404, "not_found", "That is not a correlation ID.")
        if audit is None:
            return _api_error(
                503,
                "audit_unavailable",
                "The audit trail is not connected: set AUDIT_READER_DATABASE_URL.",
            )
        try:
            found = read_timeline(audit, correlation_id, current)
        except AuditUnavailable:
            return _api_error(
                503,
                "audit_unavailable",
                "The audit trail could not be read. Try again.",
            )
        if found is None:
            return _api_error(
                404, "not_found", "The audit trail holds no events for that action."
            )
        return JSONResponse(found.model_dump(mode="json"))

    @app.get("/timelines/{correlation_id}", response_class=HTMLResponse)
    def timeline_page(request: Request, correlation_id: str) -> Response:
        """One action's timeline in plain English, from what was asked to how it
        ended (US-06b.3, ADR-025)."""
        current = visit(request)
        require(current, *TIMELINE_ROLES)
        correlation_id = known(CORRELATION_ID, correlation_id.lower())
        if audit is None:
            return page(
                request,
                "error.html",
                current,
                status_code=503,
                title="The audit trail is not connected",
                message="Set AUDIT_READER_DATABASE_URL to read timelines.",
            )
        try:
            found = read_timeline(audit, correlation_id, current)
        except AuditUnavailable:
            return page(
                request,
                "error.html",
                current,
                status_code=503,
                title="The audit trail is not available",
                message="The timeline could not be read. Try again in a moment.",
            )
        if found is None:
            raise StarletteHTTPException(404)
        return page(
            request,
            "timeline.html",
            current,
            timeline=found,
            story=tell(found),
            masked=not current.full_numbers,
        )

    @app.get("/admin/audit", response_class=HTMLResponse)
    def audit_page(
        request: Request,
        correlation_id: str = "",
        event_type: str = "",
        before: int | None = None,
    ) -> Response:
        current = visit(request)
        require(current, *RECORD_ROLES)
        context: dict[str, Any] = {
            "correlation_id": correlation_id.strip().lower(),
            "event_type": event_type if event_type in EVENT_TYPES else "",
            "event_types": EVENT_TYPES,
            "events": [],
            "older": None,
            "error": None,
        }
        if audit is None:
            context["error"] = (
                "The audit trail is not connected: set AUDIT_READER_DATABASE_URL."
            )
            return page(request, "audit.html", current, status_code=503, **context)
        try:
            rows = audit.events(
                correlation_id=context["correlation_id"] or None,
                event_type=context["event_type"] or None,
                before=before,
                limit=AUDIT_PAGE + 1,
            )
        except AuditUnavailable:
            context["error"] = (
                "The audit trail could not be read. Try again in a moment."
            )
            return page(request, "audit.html", current, status_code=503, **context)
        context["events"] = rows[:AUDIT_PAGE]
        if len(rows) > AUDIT_PAGE:
            context["older"] = rows[AUDIT_PAGE - 1].position
        return page(request, "audit.html", current, **context)

    return app


def _environment(build_sha: str | None = None) -> jinja2.Environment:
    """The pages' templates. Every page's footer shows ``build_sha``, the commit the
    image was built from, with a link to it (US-11a.5)."""
    env = jinja2.Environment(
        loader=jinja2.PackageLoader("dashboard", "templates"),
        autoescape=True,
        undefined=jinja2.StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.globals.update(
        word=wording.word,
        when=wording.when,
        ORIGIN=wording.ORIGIN,
        VERDICT=wording.VERDICT,
        STATUS=wording.STATUS,
        ROLE=wording.ROLE,
        KIND=wording.KIND,
        OUTCOME=wording.OUTCOME,
        DECISION=wording.DECISION,
        TOOL=wording.TOOL,
        REASON=wording.REASON,
        EVENT=wording.EVENT,
        SEVERITY=wording.SEVERITY,
        INCIDENT_STATUS=wording.INCIDENT_STATUS,
        INCIDENT_KIND=wording.INCIDENT_KIND,
        RISK=wording.RISK,
        ACTOR=wording.ACTOR,
        QUARANTINE_CAUSE=wording.QUARANTINE_CAUSE,
        HEALTH=wording.HEALTH,
        build=build_sha,
        commit_url=f"{SOURCE}/commit/{build_sha}" if build_sha else None,
    )
    env.filters["pretty"] = _pretty
    return env


def shown(row: IncidentRow, current: Visit) -> IncidentRow:
    """The incident as this member of staff may see it: account, transaction and
    dispute numbers masked unless their roles show them in full."""
    if current.full_numbers:
        return row
    incident = row.incident.model_copy(
        update={"summary": wording.mask(row.incident.summary)}
    )
    reason = wording.mask(row.closed_reason) if row.closed_reason else None
    return replace(row, incident=incident, closed_reason=reason)


def _masked(value: Any) -> Any:
    """``value`` with every account, transaction and dispute number in its text
    masked, however deep it sits."""
    if isinstance(value, str):
        return wording.mask(value)
    if isinstance(value, list):
        return [_masked(item) for item in value]
    if isinstance(value, dict):
        return {name: _masked(item) for name, item in value.items()}
    return value


def _api_error(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code, content={"error": {"code": code, "message": message}}
    )


def _pretty(value: Any) -> str:
    return json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False)


def _sign_in_form(
    request: Request,
    page: Any,
    settings: Settings,
    *,
    status_code: int = 200,
    error: str | None = None,
    staff_id: str = "",
    ended: bool = False,
) -> Response:
    token = new_sign_in_token()
    response = page(
        request,
        "sign_in.html",
        None,
        status_code=status_code,
        form_token=token,
        error=error,
        staff_id=staff_id,
        ended=ended,
    )
    response.set_cookie(
        SIGN_IN_COOKIE,
        token,
        max_age=1800,
        path="/",
        secure=settings.secure_cookies,
        httponly=True,
        samesite="strict",
    )
    return response


def _report_form(query: Mapping[str, Any]) -> dict[str, Any]:
    """The report form's fields, with anything not on the form left out."""
    statuses = [s for s in query.get("status", []) if s in OPEN + SETTLED]
    return {
        "status": list(dict.fromkeys(statuses)),
        "kind": query.get("kind", "")
        if query.get("kind") in ("refund", "other")
        else "",
        "created_from": str(query.get("created_from", "")).strip(),
        "created_to": str(query.get("created_to", "")).strip(),
    }


def _problem(exc: ApiError, invalid: str) -> str:
    """The error to show for a refused form."""
    if exc.code == "invalid_request":
        return invalid
    return wording.sentence(exc.message)


def _sign_in_error(exc: ApiError) -> str:
    if exc.code == "invalid_request":
        return "Enter your staff ID and password."
    return wording.sentence(exc.message)


def _explanations(
    audit: AuditReader | None, detail: ApprovalDetail, *, masked: bool
) -> tuple[list[dict[str, Any]], str | None]:
    if audit is None:
        return [], None
    try:
        found = audit.explanations(detail.approval.correlation_id)
    except AuditUnavailable:
        return [], "The explanation could not be read from the audit trail just now."
    shown = []
    for payload in found:
        evidence = payload.get("evidence") or {}
        reason = str(evidence.get("plain_english_reason", ""))
        shown.append(
            {
                "evidence": {
                    "plain_english_reason": wording.mask(reason) if masked else reason,
                    "evidence_ids": list(evidence.get("evidence_ids") or []),
                },
                "source": payload.get("source"),
            }
        )
    return shown, None
