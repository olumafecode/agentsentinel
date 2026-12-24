"""Deploy the public demo on Render's free tier (US-11a, ADR-009, ADR-027).

From the repository root, following the order in render/README.md:

    py render/deploy.py env         write .env.render with new passwords and keys
    py render/deploy.py database    check the database's own user, run the setup,
                                    then check the services' roles
    py render/deploy.py secrets     print the values the services' Blueprint asks for
    py render/deploy.py check       wake every service, check it is ready on the
                                    database, and check criterion 2's refusals

For deploying from main (US-11a.4), which the Deploy workflow does on every merge:

    py render/deploy.py github      put the Deploy workflow's settings in GitHub
    py render/deploy.py release     deploy a commit's images to every service and
                                    wait until each is live
    py render/deploy.py smoke       the check, then Vera's UC-01 (ALLOW) and UC-04
                                    (BLOCK) through the public gateway

.env.render holds the database's two addresses, which you paste in from Render, and
the passwords and keys "env" writes; `env --update` adds settings it lacks. Git
ignores it, as it ignores .env. When the file does not exist, every setting comes
from the environment instead: that is how the Deploy workflow passes them from its
GitHub environment, public-demo.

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
REPOSITORY = "olumafecode/agentsentinel"
GITHUB_ENVIRONMENT = "public-demo"
"""The GitHub environment that holds the Deploy workflow's secrets and variables."""
RENDER_API = "https://api.render.com/v1"
API_KEY = "RENDER_API_KEY"
SERVICE_ID = re.compile(r"^srv-[a-z0-9]+$")
SMOKE_SCENARIOS = ("UC-01", "UC-04")
"""One ALLOW and one BLOCK (US-11a criterion 1). Both pass again on a database that
keeps its history, unlike UC-06, which expects a fresh audit trail."""
SCENARIO_ADMIN = "USRASA001"
"""The administrator the scenario runner signs in as, to give Vera a clean record."""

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
API_SECONDS = 30
RELEASE_SECONDS = 1200
"""How long the deploys may take to go live. Render cancels one whose new instance
fails its health checks for 15 minutes."""
DEPLOY_POLL_SECONDS = 10
QUEUED_SECONDS = 60
"""How long Render may take to list a deploy it queued behind another."""
LIVE = "live"
FAILED = {
    "build_failed",
    "update_failed",
    "pre_deploy_failed",
    "canceled",
    "deactivated",
}
"""A deploy's final statuses, other than live, as Render's own CLI reads them."""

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

# For the Deploy workflow (US-11a.4). A Render API key with only the Deploys: Run
# permission, made in Render under Account Settings, API Keys, for this workspace.
RENDER_API_KEY=

# Each service's ID on Render (srv-...), from the address of its page in the Render
# Dashboard. The Deploy workflow deploys each service by its ID.
RENDER_GATEWAY_ID=
RENDER_DASHBOARD_ID=
RENDER_OPA_ID=
RENDER_RISK_ENGINE_ID=
RENDER_RAG_SERVICE_ID=
RENDER_APPROVAL_SERVICE_ID=
RENDER_BANK_ID=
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
    out: str = ""


class Shell:
    """Runs a command from the repository root, showing its output as it comes,
    unless it is captured to be read. ``env`` is added to this process's environment
    for the command alone, and ``stdin`` is sent to it."""

    def __init__(self, root: Path = ROOT) -> None:
        self.root = root

    def run(
        self,
        args: Sequence[str],
        *,
        env: Mapping[str, str] | None = None,
        stdin: str | None = None,
        capture: bool = False,
    ) -> Result:
        program = shutil.which(args[0]) or args[0]
        completed = subprocess.run(
            [program, *args[1:]],
            cwd=self.root,
            env={**os.environ, **(env or {})},
            input=stdin,
            text=True,
            encoding="utf-8",
            stdout=subprocess.PIPE if capture else None,
            check=False,
        )
        return Result(completed.returncode, completed.stdout if capture else "")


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
    return _send(request, timeout)


def render_api(
    key: str, method: str, path: str, body: Mapping[str, Any] | None = None
) -> Response:
    """Call the Render API with the Deploy workflow's key."""
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(RENDER_API + path, data=data, method=method)
    request.add_header("Authorization", f"Bearer {key}")
    request.add_header("Accept", "application/json")
    if data is not None:
        request.add_header("Content-Type", "application/json")
    return _send(request, API_SECONDS)


def _send(request: urllib.request.Request, timeout: float) -> Response:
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

    @property
    def id_setting(self) -> str:
        """The setting that gives its ID on Render, which the Deploy workflow uses."""
        return self.setting.removesuffix("_URL") + "_ID"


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
        "explanation service, the approval service and the demo bank",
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
            "bank": "ready",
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

DATABASE_SETTINGS = (
    EXTERNAL_URL,
    *(setting for _, setting, _ in ROLES),
    *(f"STAFF_PASSWORD_{staff_id}" for staff_id in STAFF),
)
"""What "database" needs: the default user's external address and the passwords."""
RELEASE_SETTINGS = (API_KEY, *(service.id_setting for service in SERVICES))
SMOKE_SETTINGS = (
    "VERA_AGENT_KEY",
    "SESSION_TOKEN_KEY",
    f"STAFF_PASSWORD_{SCENARIO_ADMIN}",
)
ADDRESS_SETTINGS = tuple(service.setting for service in SERVICES)
"""Optional: only a service Render gave an address other than its name's has one."""
CI_SECRETS = (*DATABASE_SETTINGS, API_KEY, *SMOKE_SETTINGS[:2])
"""The Deploy workflow's secrets, in its GitHub environment."""
CI_VARIABLES = tuple(service.id_setting for service in SERVICES)
"""The Deploy workflow's settings that are not secret: the services' IDs, and any
address from ADDRESS_SETTINGS that .env.render gives."""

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
    api: Callable[..., Response] | None = None,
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
    choice = env_command.add_mutually_exclusive_group()
    choice.add_argument(
        "--force", action="store_true", help="replace an existing .env.render"
    )
    choice.add_argument(
        "--update",
        action="store_true",
        help="add the settings an existing .env.render lacks, keeping every value",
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
    commands.add_parser(
        "github", help="put the Deploy workflow's settings in its GitHub environment"
    )
    for name, help_text in (
        ("release", "deploy a commit's images to every service and wait until live"),
        ("smoke", "the check, then Vera's UC-01 and UC-04 through the gateway"),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument(
            "--tag",
            default=DEFAULT_TAG,
            help=f"the images' tag: {DEFAULT_TAG}, or a commit SHA from main",
        )
    args = parser.parse_args(argv)

    try:
        if args.command == "env":
            if args.update:
                update_env(root / ENV_FILE, token=token)
            else:
                write_env(root / ENV_FILE, force=args.force, token=token)
            return 0
        settings = read_settings(root / ENV_FILE, environ)
        if args.command in ("database", "smoke") and which("docker") is None:
            raise Failed(
                "docker not found. Start Docker Desktop, then open a new terminal.", 2
            )
        if args.command == "database":
            database(
                settings,
                tag=args.tag,
                shell=shell or Shell(root),
                connect=connect or _psycopg_connect,
            )
        elif args.command == "secrets":
            print_secrets(settings, root / BLUEPRINT)
        elif args.command == "check":
            check(settings, send=send, sleep=sleep, clock=clock)
        elif args.command == "github":
            if which("gh") is None:
                raise Failed(
                    "gh, GitHub's command line, not found. Install it as "
                    "render/README.md says, then open a new terminal.",
                    2,
                )
            github(settings, shell=shell or Shell(root))
        elif args.command == "release":
            release(
                settings,
                tag=args.tag,
                blueprint=root / BLUEPRINT,
                api=api or render_api,
                sleep=sleep,
                clock=clock,
            )
        else:
            smoke(
                settings,
                tag=args.tag,
                shell=shell or Shell(root),
                send=send,
                sleep=sleep,
                clock=clock,
            )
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


def update_env(path: Path, *, token: Callable[[], str]) -> None:
    """Add the settings .env.render lacks, each with the comment above it, and keep
    every value it has."""
    if not path.exists():
        raise Failed(f"{path.name} does not exist yet. Run without --update.")
    current = path.read_text(encoding="utf-8")
    present = {
        match.group(1)
        for line in current.splitlines()
        if (match := SETTING.match(line.strip()))
    }
    template = ENV_TEMPLATE.format(**{name: token() for name in GENERATED})
    added: list[str] = []
    block: list[str] = []
    comments: list[str] = []
    for line in template.splitlines():
        match = SETTING.match(line)
        if match is None:
            comments = [*comments, line] if line.strip() else []
            continue
        if match.group(1) not in present:
            if not block or comments:
                block.extend(["", *comments])
            block.append(line)
            added.append(match.group(1))
        comments = []
    if not added:
        say(f"{path.name} already has every setting.")
        return
    text = current if current.endswith("\n") else current + "\n"
    path.write_text(text + "\n".join(block) + "\n", encoding="utf-8")
    say(f"Added {len(added)} setting(s) to {path.name}: {', '.join(added)}")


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
    started = clock()
    deadline = started + WAKE_SECONDS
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
        f"{service.label} ({urls[service.label]}): {problem}"
        for service, (problem, _) in zip(SERVICES, woken, strict=True)
        if problem
    ]
    if asleep:
        raise Failed("These services did not answer:\n  " + "\n  ".join(asleep))
    for service, (_, answered) in zip(SERVICES, woken, strict=True):
        seconds = max(0, round(answered - started))
        print(
            f"  {service.label} is up at {urls[service.label]}, "
            f"answering after {seconds} s"
        )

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
) -> tuple[str, float]:
    """Call ``url`` until it answers 200. Return what went wrong last, or an empty
    string, and the time on ``clock`` when it answered or gave up."""
    while True:
        answer = send("GET", url, None, ATTEMPT_SECONDS)
        now = clock()
        if answer.status == 200:
            return "", now
        last = f"HTTP {answer.status}" if answer.status else answer.error or "no answer"
        if now >= deadline:
            return last, now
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


# github


def github(settings: Mapping[str, str], *, shell: Shell) -> None:
    """Put the Deploy workflow's settings in its GitHub environment, which only main
    may deploy from. Secrets reach gh on standard input, never the command line."""
    secrets = ci_secrets(settings)
    variables = ci_variables(settings)
    if shell.run(["gh", "auth", "status"], capture=True).code != 0:
        raise Failed(
            "gh is not signed in to GitHub. Run gh auth login, then try again."
        )

    environment = f"repos/{REPOSITORY}/environments/{GITHUB_ENVIRONMENT}"
    say(f"Creating the GitHub environment {GITHUB_ENVIRONMENT}, open only to main")
    policy = {
        "deployment_branch_policy": {
            "protected_branches": False,
            "custom_branch_policies": True,
        }
    }
    _gh(
        shell,
        ["gh", "api", "--method", "PUT", environment, "--input", "-"],
        stdin=json.dumps(policy),
    )
    listed = _gh(
        shell, ["gh", "api", f"{environment}/deployment-branch-policies"], capture=True
    )
    names = {
        item.get("name")
        for item in json.loads(listed or "{}").get("branch_policies", [])
    }
    if "main" not in names:
        _gh(
            shell,
            [
                "gh",
                "api",
                "--method",
                "POST",
                f"{environment}/deployment-branch-policies",
                "-f",
                "name=main",
                "-f",
                "type=branch",
            ],
            capture=True,
        )

    say("Setting its secrets")
    for name, value in secrets.items():
        _gh(
            shell,
            [
                "gh",
                "secret",
                "set",
                name,
                "--env",
                GITHUB_ENVIRONMENT,
                "--repo",
                REPOSITORY,
            ],
            stdin=value,
        )
        print(f"  {name}")
    say("Setting its variables")
    for name, value in variables.items():
        _gh(
            shell,
            [
                "gh",
                "variable",
                "set",
                name,
                "--env",
                GITHUB_ENVIRONMENT,
                "--repo",
                REPOSITORY,
                "--body",
                value,
            ],
        )
        print(f"  {name} = {value}")
    say(
        f"The Deploy workflow has its {len(secrets)} secrets and "
        f"{len(variables)} variables."
    )


def ci_secrets(settings: Mapping[str, str]) -> dict[str, str]:
    """The Deploy workflow's secrets, each checked as the command that uses it would."""
    with_tls(required(settings, EXTERNAL_URL))
    values = {name: required(settings, name) for name in CI_SECRETS}
    for name in CI_SECRETS:
        if name not in (EXTERNAL_URL, API_KEY):
            password(settings, name)
    return values


def ci_variables(settings: Mapping[str, str]) -> dict[str, str]:
    """The services' IDs, and any address .env.render gives."""
    values = {service.id_setting: service_id(settings, service) for service in SERVICES}
    for service in SERVICES:
        if settings.get(service.setting):
            values[service.setting] = address(settings, service)
    return values


def service_id(settings: Mapping[str, str], service: Service) -> str:
    value = required(settings, service.id_setting)
    if not SERVICE_ID.match(value):
        raise Failed(
            f"{service.id_setting} must be the ID of {service.name} on Render, which "
            "starts srv-: copy it from the address of the service's page.",
            2,
        )
    return value


def _gh(
    shell: Shell,
    args: list[str],
    *,
    stdin: str | None = None,
    capture: bool = False,
) -> str:
    result = shell.run(args, stdin=stdin, capture=capture)
    if result.code != 0:
        raise Failed(
            f"{' '.join(args[:3])} failed; gh's message is above. The GitHub account "
            f"gh is signed in to must be an administrator of {REPOSITORY}.",
            result.code,
        )
    return result.out


# release


def release(
    settings: Mapping[str, str],
    *,
    tag: str,
    blueprint: Path,
    api: Callable[..., Response],
    sleep: Callable[[float], None],
    clock: Callable[[], float],
) -> None:
    """Deploy the images tagged ``tag`` to every service, then wait until each deploy
    is live. Render keeps the running instance until the new one passes its health
    check, so the public demo never goes down for a deploy."""
    if not TAG.match(tag):
        raise Failed(f"{tag!r} is not an image tag.", 2)
    key = required(settings, API_KEY)
    images = blueprint_images(blueprint)
    targets = [
        (service, service_id(settings, service), f"{images[service.name]}:{tag}")
        for service in SERVICES
    ]

    say(f"Deploying the images tagged {tag} to Render")
    started = {}
    for service, identifier, image in targets:
        started[service.label] = (
            identifier,
            _start(api, key, service, identifier, image, sleep, clock),
        )
        print(f"  {service.label}: {image}, deploy {started[service.label][1]}")

    say("Waiting for each deploy to go live; each can take a few minutes")
    deadline = clock() + RELEASE_SECONDS
    waiting = dict(started)
    failures = []
    while waiting:
        for label, (identifier, deploy) in list(waiting.items()):
            answer = api(key, "GET", f"/services/{identifier}/deploys/{deploy}")
            status = _field(answer, "status") if answer.status == 200 else None
            if status == LIVE:
                print(f"  {label} is live")
                del waiting[label]
            elif status in FAILED:
                print(f"  {label}: {status}")
                failures.append(f"{label}: the deploy ended {status}")
                del waiting[label]
        if not waiting:
            break
        if clock() >= deadline:
            failures += [f"{label}: still not live" for label in waiting]
            break
        sleep(DEPLOY_POLL_SECONDS)
    if failures:
        raise Failed(
            "Not every deploy went live; each service's Events page in Render shows "
            "why:\n  " + "\n  ".join(failures)
        )
    say(f"Every service runs the images tagged {tag}.")


def blueprint_images(blueprint: Path) -> dict[str, str]:
    """Each service's image in the Blueprint, without its tag."""
    import yaml

    document = yaml.safe_load(blueprint.read_text(encoding="utf-8"))
    return {
        service["name"]: service["image"]["url"].rsplit(":", 1)[0]
        for service in document["services"]
    }


def _start(
    api: Callable[..., Response],
    key: str,
    service: Service,
    identifier: str,
    image: str,
    sleep: Callable[[float], None],
    clock: Callable[[], float],
) -> str:
    """Ask Render to deploy ``image`` and return the deploy's ID."""
    path = f"/services/{identifier}/deploys"
    answer = api(key, "POST", path, {"clearCache": "do_not_clear", "imageUrl": image})
    if answer.status == 201 and _field(answer, "id"):
        return _field(answer, "id")
    if answer.status == 202:
        # Queued behind a deploy already running: Render lists it once it is queued.
        deadline = clock() + QUEUED_SECONDS
        while True:
            listed = api(key, "GET", f"{path}?status=queued&limit=1")
            found = listed.json() if listed.status == 200 else None
            if isinstance(found, list) and found:
                return found[0]["deploy"]["id"]
            if clock() >= deadline:
                raise Failed(
                    f"Render queued {service.label}'s deploy but did not list it."
                )
            sleep(POLL_SECONDS)
    reasons = {
        401: f"Render did not accept {API_KEY}.",
        403: f"{API_KEY} may not deploy: give it the Deploys: Run permission.",
        404: f"Render has no service {identifier}: check {service.id_setting}.",
    }
    detail = _field(answer, "message") or answer.error
    raise Failed(
        reasons.get(answer.status, f"Render answered HTTP {answer.status}.")
        + f" Deploying {service.label}"
        + (f": {detail}" if detail else ".")
    )


def _field(answer: Response, name: str) -> Any:
    """A field of a JSON object answer, or None."""
    document = answer.json()
    return document.get(name) if isinstance(document, dict) else None


# smoke


def smoke(
    settings: Mapping[str, str],
    *,
    tag: str,
    shell: Shell,
    send: Callable[..., Response],
    sleep: Callable[[float], None],
    clock: Callable[[], float],
) -> None:
    """The check, then one ALLOW and one BLOCK scenario through the public gateway
    (US-11a criterion 1), run by the commit's banking-agent image, the image Docker
    Compose and Kubernetes run Vera's scenarios from."""
    if not TAG.match(tag):
        raise Failed(f"{tag!r} is not an image tag.", 2)
    values = {
        "GATEWAY_URL": address(settings, _service("Gateway")),
        "VERA_AGENT_KEY": password(settings, "VERA_AGENT_KEY"),
        "SESSION_TOKEN_KEY": password(settings, "SESSION_TOKEN_KEY"),
        "APPROVAL_SERVICE_URL": address(settings, _service("Approval service")),
        "SCENARIO_ADMIN_ID": SCENARIO_ADMIN,
        "SCENARIO_ADMIN_PASSWORD": password(
            settings, f"STAFF_PASSWORD_{SCENARIO_ADMIN}"
        ),
    }
    check(settings, send=send, sleep=sleep, clock=clock)

    image = f"{REGISTRY}/banking-agent:{tag}"
    say(
        f"Running Vera's {' and '.join(SMOKE_SCENARIOS)} through the gateway with {image}"
    )
    names = [part for name in values for part in ("-e", name)]
    result = shell.run(
        [
            "docker",
            "run",
            "--rm",
            "--pull",
            "always",
            *HARDENED,
            *names,
            image,
            "run",
            *SMOKE_SCENARIOS,
        ],
        env=values,
    )
    if result.code != 0:
        raise Failed(
            "Vera's scenarios did not pass through the public gateway; the runner's "
            "output is above.",
            result.code,
        )
    say("The smoke test passed: health, one ALLOW and one BLOCK.")


def _service(label: str) -> Service:
    (found,) = [service for service in SERVICES if service.label == label]
    return found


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
