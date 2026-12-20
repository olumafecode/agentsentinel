"""Deploy the public demo on Render's free tier (US-11a, ADR-009, ADR-027).

From the repository root, following the order in render/README.md:

    py render/deploy.py env         write .env.render with new passwords and keys
    py render/deploy.py database    check the database's own user, run the setup,
                                    then check the services' roles
    py render/deploy.py secrets     print the values the services' Blueprint asks for
    py render/deploy.py check       wake every service, check it is ready on the
                                    database, and check criterion 2's refusals

.env.render holds the database's two addresses, which you paste in from Render, and
the passwords and keys "env" writes. Git ignores it, as it ignores .env. When the
file does not exist, every setting comes from the environment instead: that is how
the CD job (US-11a.4) will pass them from GitHub secrets.

"database" runs the setup images, the same ones Docker Compose runs as its setup
jobs, against the database's external address, which needs Docker and, while the
images are private, `docker login ghcr.io`. Every secret reaches Docker through the
environment, never the command line. It is safe to run again: the setup changes only
what is missing or out of date.
"""

import argparse
import json
import os
import re
import secrets as tokens
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = ".env.render"
BLUEPRINT = "render/services.render.yaml"
REGISTRY = "ghcr.io/olumafecode/agentsentinel"
DEFAULT_TAG = "main"
TAG = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")
AGENT_ID = "AGT-001"
SETTING = re.compile(r"^([A-Z][A-Z0-9_]*)=(.*)$")

EXTERNAL_URL = "RENDER_DATABASE_EXTERNAL_URL"
INTERNAL_URL = "RENDER_DATABASE_INTERNAL_URL"
ROLES = (
    ("sentinel_gateway", "AUDIT_GATEWAY_DB_PASSWORD", "AUDIT_DATABASE_URL"),
    ("audit_reader", "AUDIT_READER_DB_PASSWORD", "AUDIT_READER_DATABASE_URL"),
    ("rag_service", "RAG_DB_PASSWORD", "RAG_DATABASE_URL"),
    ("approval_service", "APPROVAL_DB_PASSWORD", "APPROVAL_DATABASE_URL"),
)
"""Each service's own database role, the setting with its password, and the setting
that gives the service its address on the private network."""
STAFF = ("USRRAPP001", "USRRAPP002", "USRRAV001", "USRASA001", "USRAUDIT001")
MIN_PASSWORD_LENGTH = 16
"""What the setup commands accept for a role's or a member of staff's password."""

WAKE_SECONDS = 240
"""How long the services may take to wake: up to a minute each on the free tier."""
ATTEMPT_SECONDS = 70
POLL_SECONDS = 5

ENV_TEMPLATE = """\
# Settings for the public demo on Render (render/README.md). Git ignores this file;
# never commit it or paste it anywhere. `py render/deploy.py env` wrote the passwords
# and keys below.

# The database's two addresses, from its page in Render: Connect, then Internal and
# External. Paste each one in full.
RENDER_DATABASE_EXTERNAL_URL=
RENDER_DATABASE_INTERNAL_URL=

# Passwords of the services' own database roles (ADR-009)
AUDIT_GATEWAY_DB_PASSWORD={AUDIT_GATEWAY_DB_PASSWORD}
AUDIT_READER_DB_PASSWORD={AUDIT_READER_DB_PASSWORD}
RAG_DB_PASSWORD={RAG_DB_PASSWORD}
APPROVAL_DB_PASSWORD={APPROVAL_DB_PASSWORD}

# First passwords of the five seeded members of staff, who sign in to the dashboard
# with their staff ID: approval maker, approval checker, analyst, administrator and
# auditor
STAFF_PASSWORD_USRRAPP001={STAFF_PASSWORD_USRRAPP001}
STAFF_PASSWORD_USRRAPP002={STAFF_PASSWORD_USRRAPP002}
STAFF_PASSWORD_USRRAV001={STAFF_PASSWORD_USRRAV001}
STAFF_PASSWORD_USRASA001={STAFF_PASSWORD_USRASA001}
STAFF_PASSWORD_USRAUDIT001={STAFF_PASSWORD_USRAUDIT001}

# Vera's key for the gateway, and the key that signs customer session tokens. The
# gateway gets both; the smoke test needs them too (US-11a.4).
VERA_AGENT_KEY={VERA_AGENT_KEY}
SESSION_TOKEN_KEY={SESSION_TOKEN_KEY}

# Optional. Your Groq API key, for explanations written by the language model. Left
# empty, every explanation is the fixed fallback (ADR-019).
GROQ_API_KEY=

# Optional. A service's address, only if Render gave it one other than
# https://<its name>.onrender.com, which happens when another account already uses
# that name. Copy it from the service's page in Render. Leave the rest empty.
RENDER_GATEWAY_URL=
RENDER_DASHBOARD_URL=
RENDER_OPA_URL=
RENDER_RISK_ENGINE_URL=
RENDER_RAG_SERVICE_URL=
RENDER_APPROVAL_SERVICE_URL=
RENDER_BANK_URL=
"""
GENERATED = (
    *(password for _, password, _ in ROLES),
    *(f"STAFF_PASSWORD_{staff_id}" for staff_id in STAFF),
    "VERA_AGENT_KEY",
    "SESSION_TOKEN_KEY",
)


class Failed(Exception):
    """A step failed. The message says what to do; the code is the exit code."""

    def __init__(self, message: str, code: int = 1) -> None:
        super().__init__(message)
        self.code = code


class DatabaseError(Exception):
    """The database could not be reached, or refused the connection."""


@dataclass(frozen=True)
class Result:
    code: int


class Shell:
    """Runs a command from the repository root, showing its output as it comes.
    ``env`` is added to this process's environment for the command alone."""

    def __init__(self, root: Path = ROOT) -> None:
        self.root = root

    def run(
        self, args: Sequence[str], *, env: Mapping[str, str] | None = None
    ) -> Result:
        program = shutil.which(args[0]) or args[0]
        completed = subprocess.run(
            [program, *args[1:]],
            cwd=self.root,
            env={**os.environ, **(env or {})},
            check=False,
        )
        return Result(completed.returncode)


@dataclass(frozen=True)
class Response:
    """An HTTP answer. ``status`` is None when no answer came."""

    status: int | None
    body: str = ""
    error: str = ""

    def json(self) -> Any:
        try:
            return json.loads(self.body)
        except ValueError:
            return None


def http(
    method: str, url: str, body: Mapping[str, Any] | None, timeout: float
) -> Response:
    """Send one request with no key or token, as anyone on the internet could."""
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as answer:
            return Response(answer.status, answer.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        return Response(exc.code, exc.read().decode("utf-8", "replace"))
    except (urllib.error.URLError, OSError) as exc:
        return Response(None, error=str(getattr(exc, "reason", exc)))


@dataclass(frozen=True)
class Service:
    label: str
    name: str
    """The service's name in render/services.render.yaml."""
    setting: str
    """The .env.render setting that gives its address, if not the usual one."""
    live: str
    """The path Render's health check calls: it answers once the process runs."""


SERVICES = (
    Service("Gateway", "agentsentinel-gateway", "RENDER_GATEWAY_URL", "/healthz"),
    Service("Dashboard", "agentsentinel-dashboard", "RENDER_DASHBOARD_URL", "/healthz"),
    Service("OPA", "agentsentinel-opa", "RENDER_OPA_URL", "/health"),
    Service(
        "Risk engine", "agentsentinel-risk-engine", "RENDER_RISK_ENGINE_URL", "/healthz"
    ),
    Service(
        "Explanation service",
        "agentsentinel-rag-service",
        "RENDER_RAG_SERVICE_URL",
        "/healthz",
    ),
    Service(
        "Approval service",
        "agentsentinel-approval-service",
        "RENDER_APPROVAL_SERVICE_URL",
        "/healthz",
    ),
    Service("Demo bank", "agentsentinel-demo-bank", "RENDER_BANK_URL", "/healthz"),
)


@dataclass(frozen=True)
class Probe:
    """One request and what its answer must be."""

    what: str
    service: str
    method: str
    path: str
    status: int
    body: Mapping[str, Any] | None = None
    fields: Mapping[str, Any] = field(default_factory=dict)
    """Fields the JSON answer must have, with their values."""


READY = (
    Probe("OPA has loaded the bank policy", "OPA", "GET", "/health?bundles=true", 200),
    Probe("The demo bank is ready", "Demo bank", "GET", "/readyz", 200),
    Probe("The risk engine has its model", "Risk engine", "GET", "/readyz", 200),
    Probe(
        "The explanation service reads the policy sections from PostgreSQL",
        "Explanation service",
        "GET",
        "/readyz",
        200,
        fields={"status": "ready", "index": "pgvector"},
    ),
    Probe(
        "The approval service keeps its records in PostgreSQL",
        "Approval service",
        "GET",
        "/readyz",
        200,
        fields={"status": "ready", "store": "postgres"},
    ),
    Probe(
        "The gateway writes the audit trail and reaches OPA, the risk engine, the "
        "explanation service and the approval service",
        "Gateway",
        "GET",
        "/readyz",
        200,
        fields={
            "audit": "ready",
            "policy": "ready",
            "risk": "ready",
            "explanations": "ready",
            "approvals": "ready",
        },
    ),
    Probe(
        "The dashboard reads the audit trail and reaches the approval service",
        "Dashboard",
        "GET",
        "/readyz",
        200,
        fields={"approvals": "ready", "audit": "ready"},
    ),
)
"""Ready, and on the database: the readiness answers say which store each uses."""

CUSTOMER = {"customer_id": "CUS-000123"}
REFUSED = (
    Probe(
        "OPA refuses a decision without its token",
        "OPA",
        "POST",
        "/v1/data/agentsentinel/gateway/decision",
        401,
        body={"input": {}},
    ),
    Probe(
        "The risk engine refuses a score without its key",
        "Risk engine",
        "POST",
        "/v1/score",
        401,
        body={},
        fields={"error.code": "missing_service_key"},
    ),
    Probe(
        "The risk engine refuses its model card without its key",
        "Risk engine",
        "GET",
        "/v1/model",
        401,
        fields={"error.code": "missing_service_key"},
    ),
    Probe(
        "The explanation service refuses to explain without its key",
        "Explanation service",
        "POST",
        "/v1/explain",
        401,
        body={},
        fields={"error.code": "missing_service_key"},
    ),
    Probe(
        "The approval service refuses to hold an action without its key",
        "Approval service",
        "POST",
        "/v1/held",
        401,
        body={},
        fields={"error.code": "missing_service_key"},
    ),
    Probe(
        "The approval service refuses settled approvals without its key",
        "Approval service",
        "GET",
        "/v1/held/settled",
        401,
        fields={"error.code": "missing_service_key"},
    ),
    Probe(
        "The approval service refuses the approvals list without a staff token",
        "Approval service",
        "GET",
        "/v1/approvals",
        401,
    ),
    Probe(
        "The approval service refuses the staff list without a staff token",
        "Approval service",
        "GET",
        "/v1/staff",
        401,
    ),
    Probe(
        "The demo bank refuses a customer lookup without a gateway token",
        "Demo bank",
        "POST",
        "/v1/tools/get_customer",
        403,
        body=CUSTOMER,
        fields={"error.code": "missing_token"},
    ),
    Probe(
        "The demo bank refuses a refund without a gateway token",
        "Demo bank",
        "POST",
        "/v1/tools/issue_refund",
        403,
        body=CUSTOMER,
        fields={"error.code": "missing_token"},
    ),
    Probe(
        "The demo bank refuses an ownership lookup without a gateway token",
        "Demo bank",
        "POST",
        "/v1/internal/owners",
        403,
        body=CUSTOMER,
        fields={"error.code": "missing_token"},
    ),
)
"""US-11a criterion 2: every service but the dashboard and the gateway refuses a
call that carries no key or token, the same calls as tests/acceptance/
test_service_keys.py."""

Connect = Callable[[str], Any]
"""Opens a database connection: psycopg.connect, or a stand-in in the tests."""


def main(
    argv: Sequence[str] | None = None,
    *,
    root: Path = ROOT,
    environ: Mapping[str, str] = os.environ,
    shell: Shell | None = None,
    connect: Connect | None = None,
    send: Callable[..., Response] = http,
    which: Callable[[str], str | None] = shutil.which,
    token: Callable[[], str] = lambda: tokens.token_urlsafe(32),
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    parser = argparse.ArgumentParser(
        prog="py render/deploy.py",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = parser.add_subparsers(dest="command", required=True)
    env_command = commands.add_parser(
        "env", help="write .env.render with new passwords and keys"
    )
    env_command.add_argument(
        "--force", action="store_true", help="replace an existing .env.render"
    )
    database_command = commands.add_parser(
        "database", help="check the database's own user, run the setup, check roles"
    )
    database_command.add_argument(
        "--tag",
        default=DEFAULT_TAG,
        help=f"the setup images' tag: {DEFAULT_TAG}, or a commit SHA from main",
    )
    commands.add_parser(
        "secrets", help="print the values the services' Blueprint asks for"
    )
    commands.add_parser("check", help="wake every service and check the deployment")
    args = parser.parse_args(argv)

    try:
        if args.command == "env":
            write_env(root / ENV_FILE, force=args.force, token=token)
            return 0
        settings = read_settings(root / ENV_FILE, environ)
        if args.command == "database":
            if which("docker") is None:
                raise Failed(
                    "docker not found. Start Docker Desktop, then open a new terminal.",
                    2,
                )
            database(
                settings,
                tag=args.tag,
                shell=shell or Shell(root),
                connect=connect or _psycopg_connect,
            )
        elif args.command == "secrets":
            print_secrets(settings, root / BLUEPRINT)
        else:
            check(settings, send=send, sleep=sleep, clock=clock)
    except Failed as exc:
        print(exc, file=sys.stderr)
        return exc.code
    except DatabaseError as exc:
        print(f"The database refused or could not be reached: {exc}", file=sys.stderr)
        return 1
    return 0


# env


def write_env(path: Path, *, force: bool, token: Callable[[], str]) -> None:
    if path.exists() and not force:
        raise Failed(
            f"{path.name} already exists and holds the passwords the database was set "
            "up with. Pass --force only to start again with a new database."
        )
    path.write_text(
        ENV_TEMPLATE.format(**{name: token() for name in GENERATED}), encoding="utf-8"
    )
    say(f"Wrote {path.name} with new passwords and keys. Keep it out of git.")
    print(
        "Next: paste the database's internal and external addresses into it, then "
        "run: py render/deploy.py database"
    )


def read_settings(path: Path, environ: Mapping[str, str]) -> dict[str, str]:
    """The settings in .env.render, or the environment's when there is no file."""
    if not path.exists():
        return {name: value for name, value in environ.items() if value}
    settings = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        match = SETTING.match(line.strip())
        if match and match.group(2).strip():
            settings[match.group(1)] = match.group(2).strip()
    return settings


def required(settings: Mapping[str, str], name: str) -> str:
    value = settings.get(name, "")
    if not value:
        raise Failed(f"{name} is not set. See render/README.md.", 2)
    return value


def password(settings: Mapping[str, str], name: str) -> str:
    value = required(settings, name)
    if len(value) < MIN_PASSWORD_LENGTH:
        raise Failed(
            f"{name} must be at least {MIN_PASSWORD_LENGTH} characters long.", 2
        )
    return value


# database


@dataclass(frozen=True)
class Setup:
    label: str
    image: str
    command: tuple[str, ...]
    settings: Callable[[str, Mapping[str, str]], dict[str, str]]
    """The setup's settings, from the default user's address and .env.render."""


def _audit_settings(admin: str, settings: Mapping[str, str]) -> dict[str, str]:
    return {
        "AUDIT_ADMIN_DATABASE_URL": admin,
        "AUDIT_GATEWAY_DB_PASSWORD": password(settings, "AUDIT_GATEWAY_DB_PASSWORD"),
        "AUDIT_READER_DB_PASSWORD": password(settings, "AUDIT_READER_DB_PASSWORD"),
    }


def _rag_settings(admin: str, settings: Mapping[str, str]) -> dict[str, str]:
    secret = password(settings, "RAG_DB_PASSWORD")
    return {
        "RAG_ADMIN_DATABASE_URL": admin,
        "RAG_DB_PASSWORD": secret,
        "RAG_DATABASE_URL": as_role(admin, "rag_service", secret),
    }


def _approval_settings(admin: str, settings: Mapping[str, str]) -> dict[str, str]:
    secret = password(settings, "APPROVAL_DB_PASSWORD")
    return {
        "APPROVAL_ADMIN_DATABASE_URL": admin,
        "APPROVAL_DB_PASSWORD": secret,
        "APPROVAL_DATABASE_URL": as_role(admin, "approval_service", secret),
        **{
            f"STAFF_PASSWORD_{staff_id}": password(
                settings, f"STAFF_PASSWORD_{staff_id}"
            )
            for staff_id in STAFF
        },
    }


SETUPS = (
    Setup("audit trail", "audit-service", ("migrate",), _audit_settings),
    Setup(
        "explanation service",
        "rag-service",
        ("python", "-m", "rag_service", "setup"),
        _rag_settings,
    ),
    Setup(
        "approval service",
        "approval-service",
        ("python", "-m", "approval_service", "setup"),
        _approval_settings,
    ),
)
"""The same setups, images and commands as Docker Compose's setup jobs."""

HARDENED = (
    "--read-only",
    "--tmpfs",
    "/tmp",
    "--security-opt",
    "no-new-privileges:true",
    "--cap-drop",
    "ALL",
)
"""As docker-compose.yml runs every container."""


def database(
    settings: Mapping[str, str], *, tag: str, shell: Shell, connect: Connect
) -> None:
    if not TAG.match(tag):
        raise Failed(f"{tag!r} is not an image tag.", 2)
    admin = with_tls(required(settings, EXTERNAL_URL))
    setups = [(setup, setup.settings(admin, settings)) for setup in SETUPS]

    say("Checking the database's own user, as ADR-009 asks before anything else")
    check_owner(connect, admin)

    for setup, values in setups:
        image = f"{REGISTRY}/{setup.image}:{tag}"
        say(f"Setting up the {setup.label} with {image}")
        names = [part for name in values for part in ("-e", name)]
        result = shell.run(
            ["docker", "run", "--rm", "--pull", "always", *HARDENED, *names, image]
            + list(setup.command),
            env=values,
        )
        if result.code != 0:
            raise Failed(
                f"The {setup.label}'s setup failed; its output is above. If Docker "
                "could not pull the image, run docker login ghcr.io as "
                "render/README.md says.",
                result.code,
            )

    say("Checking the services' own roles")
    check_roles(connect, admin, settings)
    say(
        "The database is ready. Next, create the services' Blueprint with the values "
        "from: py render/deploy.py secrets"
    )


def check_owner(connect: Connect, admin: str) -> None:
    """Stop unless the database's own user can create the services' roles and has
    pgvector to enable."""
    with connect(admin) as conn:
        row = conn.execute(
            "SELECT current_user, r.rolsuper, r.rolcreaterole, r.rolcreatedb,"
            " current_setting('server_version'),"
            " EXISTS (SELECT 1 FROM pg_available_extensions WHERE name = 'vector')"
            " FROM pg_roles r WHERE r.rolname = current_user"
        ).fetchone()
    user, superuser, createrole, createdb, version, vector = row
    print(f"  User: {user}")
    print(f"  Superuser: {_yes(superuser)}")
    print(f"  Can create roles: {_yes(createrole)}")
    print(f"  Can create databases: {_yes(createdb)}")
    print(f"  PostgreSQL {version}, pgvector available: {_yes(vector)}")
    if not (superuser or createrole):
        raise Failed(
            f"{user} cannot create roles, so the services cannot have their own "
            "limited roles. Stop here: ADR-009 is revisited before the deployment "
            "goes further."
        )
    if not vector:
        raise Failed(
            "pgvector is not available on this database, and the explanation "
            "service needs it (ADR-005). Check the database's PostgreSQL version."
        )


def check_roles(connect: Connect, admin: str, settings: Mapping[str, str]) -> None:
    """Each role logs in with its password and has no right beyond its own tables."""
    problems = []
    with connect(admin) as conn:
        for role, setting, _ in ROLES:
            row = conn.execute(
                "SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication,"
                " rolbypassrls, rolcanlogin FROM pg_roles WHERE rolname = %s",
                (role,),
            ).fetchone()
            if row is None:
                problems.append(f"{role} does not exist")
                continue
            names = ("SUPERUSER", "CREATEDB", "CREATEROLE", "REPLICATION", "BYPASSRLS")
            extra = [name for name, held in zip(names, row[:5], strict=True) if held]
            if extra:
                problems.append(f"{role} has {', '.join(extra)}")
            if not row[5]:
                problems.append(f"{role} cannot log in")
    for role, setting, _ in ROLES:
        try:
            with connect(as_role(admin, role, password(settings, setting))) as conn:
                user = conn.execute("SELECT current_user").fetchone()[0]
        except DatabaseError as exc:
            problems.append(f"{role} cannot log in: {exc}")
            continue
        if user != role:
            problems.append(f"{role} logged in as {user}")
        else:
            print(f"  {role}: logs in, and is no superuser and cannot create roles")
    if problems:
        raise Failed(
            "The roles are not as the setup leaves them:\n  " + "\n  ".join(problems)
        )


def _psycopg_connect(url: str) -> Any:
    import psycopg

    try:
        return psycopg.connect(url, connect_timeout=30)
    except psycopg.Error as exc:
        raise DatabaseError(str(exc)) from exc


def _yes(value: object) -> str:
    return "yes" if value else "no"


# secrets


def print_secrets(settings: Mapping[str, str], blueprint: Path) -> None:
    """Print each value the services' Blueprint asks for, service by service."""
    internal = required(settings, INTERNAL_URL)
    host = urlsplit(internal).hostname or ""
    external_host = urlsplit(settings.get(EXTERNAL_URL, "")).hostname
    if not host or host == external_host or host.endswith(".render.com"):
        raise Failed(
            f"{INTERNAL_URL} must be the database's internal address, from Connect, "
            "then Internal: the services reach the database over Render's private "
            "network (US-11a criterion 2).",
            2,
        )
    values = {
        url_setting: as_role(internal, role, password(settings, setting))
        for role, setting, url_setting in ROLES
    }
    values["AGENT_KEYS"] = f"{AGENT_ID}:{password(settings, 'VERA_AGENT_KEY')}"
    values["SESSION_TOKEN_KEY"] = password(settings, "SESSION_TOKEN_KEY")
    values["GROQ_API_KEY"] = settings.get("GROQ_API_KEY", "")

    asked = asked_for(blueprint)
    unknown = [key for keys in asked.values() for key in keys if key not in values]
    if unknown:
        raise Failed(
            f"render/deploy.py has no value for {', '.join(unknown)}, which the "
            "Blueprint asks for."
        )
    say(
        "Paste each value into the field of the same name. Share this output with no one."
    )
    for service, keys in asked.items():
        print(f"\n{service}")
        for key in keys:
            print(f"  {key}")
            print(f"    {values[key] or '(leave empty)'}")


def asked_for(blueprint: Path) -> dict[str, list[str]]:
    """The settings each service's Blueprint entry asks for (sync: false)."""
    import yaml

    document = yaml.safe_load(blueprint.read_text(encoding="utf-8"))
    return {
        service["name"]: [
            variable["key"]
            for variable in service.get("envVars", [])
            if variable.get("sync") is False
        ]
        for service in document["services"]
        if any(variable.get("sync") is False for variable in service.get("envVars", []))
    }


# check


def check(
    settings: Mapping[str, str],
    *,
    send: Callable[..., Response],
    sleep: Callable[[float], None],
    clock: Callable[[], float],
) -> None:
    urls = {service.label: address(settings, service) for service in SERVICES}
    say("Waking every service; each can take up to a minute")
    deadline = clock() + WAKE_SECONDS
    with ThreadPoolExecutor(max_workers=len(SERVICES)) as pool:
        woken = list(
            pool.map(
                lambda service: _wake(
                    send, urls[service.label] + service.live, deadline, sleep, clock
                ),
                SERVICES,
            )
        )
    asleep = [
        f"{service.label} ({urls[service.label]}): {answer}"
        for service, answer in zip(SERVICES, woken, strict=True)
        if answer
    ]
    if asleep:
        raise Failed("These services did not answer:\n  " + "\n  ".join(asleep))
    for service in SERVICES:
        print(f"  {service.label} is up at {urls[service.label]}")

    say("Checking each service is ready, on the database")
    failures = _run(READY, urls, send, sleep=sleep, clock=clock, deadline=clock() + 120)
    say("Checking criterion 2: no key or token, no answer")
    failures += _run(REFUSED, urls, send, sleep=sleep, clock=clock, deadline=clock())
    if failures:
        raise Failed(f"{failures} check(s) failed; see above.")
    say("Every check passed.")


def address(settings: Mapping[str, str], service: Service) -> str:
    """The service's public address: https://<its name>.onrender.com, unless
    .env.render gives another."""
    url = settings.get(service.setting) or f"https://{service.name}.onrender.com"
    if not url.startswith("https://"):
        raise Failed(f"{service.setting} must start with https://.", 2)
    return url.rstrip("/")


def _wake(
    send: Callable[..., Response],
    url: str,
    deadline: float,
    sleep: Callable[[float], None],
    clock: Callable[[], float],
) -> str:
    """Call ``url`` until it answers 200: an empty string, or what went wrong last."""
    while True:
        answer = send("GET", url, None, ATTEMPT_SECONDS)
        if answer.status == 200:
            return ""
        last = f"HTTP {answer.status}" if answer.status else answer.error or "no answer"
        if clock() >= deadline:
            return last
        sleep(POLL_SECONDS)


def _run(
    probes: Sequence[Probe],
    urls: Mapping[str, str],
    send: Callable[..., Response],
    *,
    sleep: Callable[[float], None],
    clock: Callable[[], float],
    deadline: float,
) -> int:
    """Run each probe, trying again until ``deadline``; print each outcome and return
    how many failed."""
    failures = 0
    for probe in probes:
        while True:
            answer = send(
                probe.method,
                urls[probe.service] + probe.path,
                probe.body,
                ATTEMPT_SECONDS,
            )
            problem = _problem(probe, answer)
            if not problem or clock() >= deadline:
                break
            sleep(POLL_SECONDS)
        if problem:
            failures += 1
            print(f"  FAIL  {probe.what}: {problem}")
        else:
            print(f"  ok    {probe.what} (HTTP {probe.status})")
    return failures


def _problem(probe: Probe, answer: Response) -> str:
    """What is wrong with ``answer`` for ``probe``, or an empty string."""
    if answer.status != probe.status:
        got = f"HTTP {answer.status}" if answer.status else answer.error or "no answer"
        return f"expected HTTP {probe.status}, got {got}"
    if not probe.fields:
        return ""
    document = answer.json()
    wrong = []
    for path, expected in probe.fields.items():
        value: Any = document
        for part in path.split("."):
            value = value.get(part) if isinstance(value, dict) else None
        if value != expected:
            wrong.append(f"{path} is {value!r}, not {expected!r}")
    return "; ".join(wrong)


# addresses


def with_tls(url: str) -> str:
    """``url`` with sslmode=require: the external address crosses the internet."""
    parts = urlsplit(url)
    if parts.scheme not in ("postgres", "postgresql") or not parts.hostname:
        raise Failed(
            f"{EXTERNAL_URL} must be the database's external address, starting "
            "postgresql://, from Connect, then External.",
            2,
        )
    query = [(key, value) for key, value in parse_qsl(parts.query) if key != "sslmode"]
    query.append(("sslmode", "require"))
    return urlunsplit(parts._replace(query=urlencode(query)))


def as_role(url: str, role: str, secret: str) -> str:
    """``url`` with ``role`` and its password in place of the default user's."""
    parts = urlsplit(url)
    if parts.scheme not in ("postgres", "postgresql") or not parts.hostname:
        raise Failed(f"{url.split('@')[-1]!r} is not a database address.", 2)
    host = parts.hostname
    location = f"{host}:{parts.port}" if parts.port else host
    netloc = f"{quote(role, safe='')}:{quote(secret, safe='')}@{location}"
    return urlunsplit(("postgresql", netloc, parts.path, parts.query, ""))


def say(message: str) -> None:
    print(f"\n==> {message}", flush=True)


if __name__ == "__main__":
    sys.exit(main())
