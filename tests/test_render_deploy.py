"""render/deploy.py checks Render's default user before anything else, runs the setup
images with every secret kept off the command line, prints exactly what the services'
Blueprint asks for, and checks the deployment as anyone on the internet would see it
(US-11a.3, ADR-009, ADR-027).

Docker, the database and the services are stand-ins here, except in the last tests,
which run the real checks against PostgreSQL as a hosted database's own user.
"""

import http.server
import importlib.util
import itertools
import json
import re
import threading
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from approval_service.migrate import migrate as migrate_approvals
from rag_service.migrate import migrate as migrate_rag
from sentinel_audit.migrate import migrate as migrate_audit

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("deploy", ROOT / "render" / "deploy.py")
deploy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deploy)

EXTERNAL = (
    "postgresql://agentsentinel:owner-password-0123456789"
    "@dpg-abc123-a.ohio-postgres.render.com/agentsentinel"
)
INTERNAL = (
    "postgresql://agentsentinel:owner-password-0123456789@dpg-abc123-a/agentsentinel"
)
PASSWORDS = {
    name: f"{name.lower().replace('_', '-')}-0123456789" for name in deploy.GENERATED
}
SETTINGS = {
    deploy.EXTERNAL_URL: EXTERNAL,
    deploy.INTERNAL_URL: INTERNAL,
    **PASSWORDS,
}
SHA = "4ccdba8" + "0" * 33
OWNER = ("agentsentinel", False, True, True, "17.6", True)
LIMITED = (False, False, False, False, False, True)


def write_settings(root: Path, settings: dict[str, str]) -> None:
    lines = [f"{name}={value}" for name, value in settings.items()]
    (root / deploy.ENV_FILE).write_text("\n".join(lines) + "\n", encoding="utf-8")


@pytest.fixture
def root(tmp_path):
    """A repository root holding .env.render and the real services' Blueprint."""
    (tmp_path / "render").mkdir()
    (tmp_path / deploy.BLUEPRINT).write_text(
        (ROOT / deploy.BLUEPRINT).read_text(encoding="utf-8"), encoding="utf-8"
    )
    write_settings(tmp_path, SETTINGS)
    return tmp_path


class FakeShell:
    """Records each command, its environment and what it got on standard input.
    ``outputs`` answers a captured command, matched by the start of its arguments."""

    def __init__(self, codes=(), outputs=None):
        self.calls = []
        self.inputs = []
        self.codes = list(codes)
        self.outputs = outputs or {}

    def run(self, args, *, env=None, stdin=None, capture=False):
        self.calls.append((list(args), dict(env or {})))
        self.inputs.append(stdin)
        out = next(
            (
                out
                for start, out in self.outputs.items()
                if list(args[: len(start)]) == list(start)
            ),
            "",
        )
        return deploy.Result(
            self.codes.pop(0) if self.codes else 0, out if capture else ""
        )


class FakeDatabase:
    """Answers the queries render/deploy.py sends, as Render's database would."""

    def __init__(self, owner=OWNER, rights=None, refused=()):
        self.owner = owner
        self.rights = {role: LIMITED for role, _, _ in deploy.ROLES}
        self.rights.update(rights or {})
        self.refused = set(refused)
        self.urls = []

    def __call__(self, url):
        self.urls.append(url)
        user = urlsplit(url).username
        if user in self.refused:
            raise deploy.DatabaseError(f'password authentication failed for "{user}"')
        return FakeConnection(self, user)


class FakeConnection:
    def __init__(self, database, user):
        self.database, self.user = database, user

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, query, params=None):
        if "current_setting('server_version')" in query:
            return FakeCursor(self.database.owner)
        if "FROM pg_roles WHERE rolname = %s" in query:
            return FakeCursor(self.database.rights.get(params[0]))
        if query == "SELECT current_user":
            return FakeCursor((self.user,))
        raise AssertionError(f"unexpected query: {query}")


class FakeCursor:
    def __init__(self, row):
        self.row = row

    def fetchone(self):
        return self.row


def run(root, *argv, shell=None, connect=None, send=None, environ=None, **kwargs):
    return deploy.main(
        list(argv),
        root=root,
        environ=environ or {},
        shell=shell or FakeShell(),
        connect=connect or FakeDatabase(),
        send=send or Internet(),
        which=kwargs.pop("which", lambda tool: f"/usr/bin/{tool}"),
        sleep=lambda seconds: None,
        clock=kwargs.pop("clock", itertools.count(step=10).__next__),
        **kwargs,
    )


# env


def test_env_writes_a_new_long_random_value_for_every_generated_setting(
    tmp_path, capsys
):
    assert run(tmp_path, "env") == 0

    written = dict(
        re.findall(
            r"^([A-Z][A-Z0-9_]*)=(.*)$",
            (tmp_path / ".env.render").read_text(),
            flags=re.MULTILINE,
        )
    )
    generated = {name: written[name] for name in deploy.GENERATED}
    assert all(len(value) >= 32 for value in generated.values())
    assert all(re.fullmatch(r"[A-Za-z0-9_-]+", value) for value in generated.values())
    assert len(set(generated.values())) == len(generated)
    left_empty = {name for name, value in written.items() if not value}
    assert left_empty == {
        deploy.EXTERNAL_URL,
        deploy.INTERNAL_URL,
        "GROQ_API_KEY",
        deploy.API_KEY,
        *(service.setting for service in deploy.SERVICES),
        *(service.id_setting for service in deploy.SERVICES),
    }
    assert "py render/deploy.py database" in capsys.readouterr().out


def test_env_never_replaces_the_passwords_a_database_was_set_up_with(root, capsys):
    before = (root / ".env.render").read_text()

    assert run(root, "env") == 1
    assert (root / ".env.render").read_text() == before
    assert "--force" in capsys.readouterr().err
    assert run(root, "env", "--force") == 0
    assert (root / ".env.render").read_text() != before


def test_git_ignores_the_settings_file():
    ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()

    assert ".env.*" in ignored
    assert "!.env.render" not in ignored


def test_without_the_file_every_setting_comes_from_the_environment(tmp_path):
    environment = {"RAG_DB_PASSWORD": "from-the-environment-0123", "EMPTY": ""}

    settings = deploy.read_settings(tmp_path / ".env.render", environment)

    assert settings == {"RAG_DB_PASSWORD": "from-the-environment-0123"}


def test_with_the_file_the_environment_is_not_read(tmp_path):
    write_settings(
        tmp_path, {"RAG_DB_PASSWORD": "from-the-file-0123456789", "GROQ_API_KEY": ""}
    )

    settings = deploy.read_settings(
        tmp_path / ".env.render",
        {"RAG_DB_PASSWORD": "from-the-environment-0123", "GROQ_API_KEY": "gsk_x"},
    )

    assert settings == {"RAG_DB_PASSWORD": "from-the-file-0123456789"}


# database


def test_database_checks_the_default_user_then_sets_up_then_checks_the_roles(
    root, capsys
):
    shell, database = FakeShell(), FakeDatabase()

    assert run(root, "database", shell=shell, connect=database) == 0

    runs = [
        (args[-len(setup.command) - 1], tuple(args[-len(setup.command) :]))
        for (args, _), setup in zip(shell.calls, deploy.SETUPS, strict=True)
    ]
    assert runs == [
        (f"{deploy.REGISTRY}/audit-service:main", ("migrate",)),
        (
            f"{deploy.REGISTRY}/rag-service:main",
            ("python", "-m", "rag_service", "setup"),
        ),
        (
            f"{deploy.REGISTRY}/approval-service:main",
            ("python", "-m", "approval_service", "setup"),
        ),
    ]
    owner = urlsplit(database.urls[0])
    assert owner.username == "agentsentinel"
    assert parse_qs(owner.query) == {"sslmode": ["require"]}
    assert [urlsplit(url).username for url in database.urls[1:]] == [
        "agentsentinel",
        "sentinel_gateway",
        "audit_reader",
        "rag_service",
        "approval_service",
    ]
    out = capsys.readouterr().out
    assert "Can create roles: yes" in out
    assert "py render/deploy.py secrets" in out


def test_every_setup_runs_hardened_from_a_fresh_pull_with_secrets_only_in_its_environment(
    root,
):
    shell = FakeShell()

    assert run(root, "database", shell=shell) == 0

    for args, env in shell.calls:
        assert args[:5] == ["docker", "run", "--rm", "--pull", "always"]
        assert args[5:12] == list(deploy.HARDENED)
        named = [args[i + 1] for i, part in enumerate(args) if part == "-e"]
        assert named == list(env)
        for value in env.values():
            assert all(value not in part for part in args)
    _, audit = shell.calls[0]
    assert audit == {
        "AUDIT_ADMIN_DATABASE_URL": EXTERNAL + "?sslmode=require",
        "AUDIT_GATEWAY_DB_PASSWORD": PASSWORDS["AUDIT_GATEWAY_DB_PASSWORD"],
        "AUDIT_READER_DB_PASSWORD": PASSWORDS["AUDIT_READER_DB_PASSWORD"],
    }
    _, rag = shell.calls[1]
    assert rag["RAG_DATABASE_URL"] == (
        f"postgresql://rag_service:{PASSWORDS['RAG_DB_PASSWORD']}"
        "@dpg-abc123-a.ohio-postgres.render.com/agentsentinel?sslmode=require"
    )
    _, approvals = shell.calls[2]
    assert {name for name in approvals if name.startswith("STAFF_PASSWORD_")} == {
        f"STAFF_PASSWORD_{staff_id}" for staff_id in deploy.STAFF
    }
    assert approvals["APPROVAL_DATABASE_URL"].startswith(
        "postgresql://approval_service:"
    )


def test_the_ci_job_can_set_up_a_commits_own_images(root):
    shell = FakeShell()

    assert run(root, "database", "--tag", SHA, shell=shell) == 0
    assert all(f":{SHA}" in " ".join(args) for args, _ in shell.calls)


def test_it_stops_before_any_setup_when_the_default_user_cannot_create_roles(
    root, capsys
):
    shell = FakeShell()
    owner = ("agentsentinel", False, False, True, "17.6", True)

    assert run(root, "database", shell=shell, connect=FakeDatabase(owner=owner)) == 1
    assert shell.calls == []
    err = capsys.readouterr().err
    assert "cannot create roles" in err
    assert "ADR-009 is revisited" in err


def test_it_stops_before_any_setup_without_pgvector(root, capsys):
    shell = FakeShell()
    owner = ("agentsentinel", False, True, True, "17.6", False)

    assert run(root, "database", shell=shell, connect=FakeDatabase(owner=owner)) == 1
    assert shell.calls == []
    assert "pgvector" in capsys.readouterr().err


def test_a_failed_setup_stops_the_rest(root, capsys):
    shell = FakeShell(codes=[0, 125])
    database = FakeDatabase()

    assert run(root, "database", shell=shell, connect=database) == 125
    assert len(shell.calls) == 2
    assert len(database.urls) == 1
    assert "docker login ghcr.io" in capsys.readouterr().err


def test_a_role_with_extra_rights_or_no_login_fails_the_check(root, capsys):
    database = FakeDatabase(
        rights={"rag_service": (False, True, False, False, False, True)},
        refused={"audit_reader"},
    )

    assert run(root, "database", connect=database) == 1
    err = capsys.readouterr().err
    assert "rag_service has CREATEDB" in err
    assert "audit_reader cannot log in" in err


def test_nothing_runs_without_every_password(root, capsys):
    settings = dict(SETTINGS)
    del settings["STAFF_PASSWORD_USRAUDIT001"]
    write_settings(root, settings)
    shell, database = FakeShell(), FakeDatabase()

    assert run(root, "database", shell=shell, connect=database) == 2
    assert shell.calls == [] and database.urls == []
    assert "STAFF_PASSWORD_USRAUDIT001 is not set" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"RAG_DB_PASSWORD": "short"}, "RAG_DB_PASSWORD must be at least 16"),
        (
            {deploy.EXTERNAL_URL: "dpg-abc123-a"},
            "must be the database's external address",
        ),
    ],
)
def test_a_bad_setting_is_named(root, capsys, change, message):
    write_settings(root, {**SETTINGS, **change})

    assert run(root, "database") == 2
    assert message in capsys.readouterr().err


def test_a_tag_must_be_an_image_tag(root, capsys):
    assert run(root, "database", "--tag", "main; rm -rf /") == 2
    assert "is not an image tag" in capsys.readouterr().err


def test_without_docker_it_says_what_to_do(root, capsys):
    assert run(root, "database", which=lambda tool: None) == 2
    assert "Start Docker Desktop" in capsys.readouterr().err


def test_an_unreachable_database_is_reported_without_a_traceback(root, capsys):
    database = FakeDatabase(refused={"agentsentinel"})

    assert run(root, "database", connect=database) == 1
    assert "could not be reached" in capsys.readouterr().err


# secrets


def test_secrets_prints_each_value_the_blueprint_asks_for(root, capsys):
    assert run(root, "secrets") == 0

    out = capsys.readouterr().out
    printed = dict(re.findall(r"^  ([A-Z_]+)\n    (.*)$", out, flags=re.MULTILINE))
    roles = {url: (role, setting) for role, setting, url in deploy.ROLES}
    for url, (role, setting) in roles.items():
        assert printed[url] == (
            f"postgresql://{role}:{PASSWORDS[setting]}@dpg-abc123-a/agentsentinel"
        )
    assert printed["AGENT_KEYS"] == f"AGT-001:{PASSWORDS['VERA_AGENT_KEY']}"
    assert printed["SESSION_TOKEN_KEY"] == PASSWORDS["SESSION_TOKEN_KEY"]
    assert printed["GROQ_API_KEY"] == "(leave empty)"
    asked = deploy.asked_for(ROOT / deploy.BLUEPRINT)
    assert set(printed) == {key for keys in asked.values() for key in keys}
    for service in asked:
        assert f"\n{service}\n" in out


def test_secrets_passes_on_a_groq_key(root, capsys):
    write_settings(root, {**SETTINGS, "GROQ_API_KEY": "gsk_example"})

    assert run(root, "secrets") == 0
    assert "  GROQ_API_KEY\n    gsk_example\n" in capsys.readouterr().out


@pytest.mark.parametrize(
    "internal",
    [
        EXTERNAL,
        "postgresql://agentsentinel:pw@dpg-other-a.oregon-postgres.render.com/db",
    ],
)
def test_the_services_must_reach_the_database_on_the_private_network(
    root, capsys, internal
):
    write_settings(root, {**SETTINGS, deploy.INTERNAL_URL: internal})

    assert run(root, "secrets") == 2
    assert "private network" in capsys.readouterr().err


# check


def ok(body=None):
    return deploy.Response(200, json.dumps(body or {"status": "ok"}))


def refused(status, code=None):
    body = {"error": {"code": code}} if code else {"detail": "unauthorized"}
    return deploy.Response(status, json.dumps(body))


class Internet:
    """The deployed services as Render serves them, at their usual addresses."""

    def __init__(self, changes=None, sequences=None):
        base = {
            service.label: f"https://{service.name}.onrender.com"
            for service in deploy.SERVICES
        }
        self.answers = {}
        for service in deploy.SERVICES:
            self.answers[("GET", base[service.label] + service.live)] = ok()
        ready = {
            "OPA": ok({}),
            "Demo bank": ok({"status": "ready", "seed": 20270115}),
            "Risk engine": ok({"status": "ready", "model_version": "1.1.0"}),
            "Explanation service": ok({"status": "ready", "index": "pgvector"}),
            "Approval service": ok({"status": "ready", "store": "postgres"}),
            "Gateway": ok(
                {
                    "status": "ready",
                    "audit": "ready",
                    "policy": "ready",
                    "risk": "ready",
                    "explanations": "ready",
                    "approvals": "ready",
                    "bank": "ready",
                }
            ),
            "Dashboard": ok(
                {"status": "ready", "approvals": "ready", "audit": "ready"}
            ),
        }
        for probe in deploy.READY:
            self.answers[(probe.method, base[probe.service] + probe.path)] = ready[
                probe.service
            ]
        for probe in deploy.REFUSED:
            code = probe.fields.get("error.code")
            self.answers[(probe.method, base[probe.service] + probe.path)] = refused(
                probe.status, code
            )
        self.answers.update(changes or {})
        self.sequences = {key: list(value) for key, value in (sequences or {}).items()}
        self.calls = []
        self.lock = threading.Lock()

    def __call__(self, method, url, body, timeout):
        with self.lock:
            self.calls.append((method, url, body))
            sequence = self.sequences.get((method, url))
            if sequence:
                return sequence.pop(0) if len(sequence) > 1 else sequence[0]
        return self.answers.get(
            (method, url), deploy.Response(None, error="no such host")
        )


def test_check_wakes_every_service_then_checks_readiness_and_refusals(root, capsys):
    internet = Internet()

    assert run(root, "check", send=internet) == 0

    woken = {url for method, url, _ in internet.calls[: len(deploy.SERVICES)]}
    assert woken == {
        f"https://{service.name}.onrender.com{service.live}"
        for service in deploy.SERVICES
    }
    out = capsys.readouterr().out
    assert out.count("  ok    ") == len(deploy.READY) + len(deploy.REFUSED)
    assert "Every check passed." in out


def test_a_service_given_another_address_is_checked_there(root):
    write_settings(
        root,
        {**SETTINGS, "RENDER_OPA_URL": "https://agentsentinel-opa-x1y2.onrender.com/"},
    )
    internet = Internet()
    moved = {
        (method, url.replace("agentsentinel-opa.", "agentsentinel-opa-x1y2.")): answer
        for (method, url), answer in internet.answers.items()
        if "agentsentinel-opa." in url
    }
    internet.answers.update(moved)

    assert run(root, "check", send=internet) == 0
    assert all("agentsentinel-opa." not in url for _, url, _ in internet.calls)


def test_an_address_must_be_https(root, capsys):
    write_settings(
        root,
        {**SETTINGS, "RENDER_BANK_URL": "http://agentsentinel-demo-bank.onrender.com"},
    )

    assert run(root, "check") == 2
    assert "RENDER_BANK_URL must start with https://" in capsys.readouterr().err


def test_a_service_that_does_not_wake_is_named(root, capsys):
    url = "https://agentsentinel-risk-engine.onrender.com/healthz"
    internet = Internet(changes={("GET", url): deploy.Response(502, "Bad Gateway")})

    assert run(root, "check", send=internet) == 1
    err = capsys.readouterr().err
    assert (
        "Risk engine (https://agentsentinel-risk-engine.onrender.com): HTTP 502" in err
    )


def test_a_service_is_given_time_to_become_ready(root):
    url = "https://agentsentinel-gateway.onrender.com/readyz"
    internet = Internet()
    not_ready = deploy.Response(
        503, json.dumps({"status": "not_ready", "policy": "unavailable"})
    )
    internet.sequences[("GET", url)] = [
        not_ready,
        not_ready,
        internet.answers[("GET", url)],
    ]

    assert run(root, "check", send=internet) == 0


@pytest.mark.parametrize(
    ("service", "path", "answer", "message"),
    [
        (
            "agentsentinel-approval-service",
            "/readyz",
            ok({"status": "ready", "store": "memory"}),
            "store is 'memory', not 'postgres'",
        ),
        (
            "agentsentinel-rag-service",
            "/readyz",
            ok({"status": "ready", "index": "memory"}),
            "index is 'memory', not 'pgvector'",
        ),
        (
            "agentsentinel-dashboard",
            "/readyz",
            ok({"status": "ready", "approvals": "ready", "audit": "not_configured"}),
            "audit is 'not_configured', not 'ready'",
        ),
        (
            "agentsentinel-risk-engine",
            "/v1/score",
            ok({"score": 0.1}),
            "expected HTTP 401, got HTTP 200",
        ),
        (
            "agentsentinel-demo-bank",
            "/v1/tools/issue_refund",
            ok({"refund_id": "RFD-1"}),
            "expected HTTP 403, got HTTP 200",
        ),
    ],
)
def test_a_service_off_the_database_or_open_to_anyone_fails_the_check(
    root, capsys, service, path, answer, message
):
    method = "GET" if path == "/readyz" else "POST"
    internet = Internet(
        changes={(method, f"https://{service}.onrender.com{path}"): answer}
    )

    assert run(root, "check", send=internet) == 1
    assert message in capsys.readouterr().out


@pytest.fixture
def no_proxy(monkeypatch):
    """Reach 127.0.0.1 directly, even on a machine with a proxy configured."""
    for name in ("no_proxy", "NO_PROXY"):
        monkeypatch.setenv(name, "127.0.0.1,localhost")


def test_the_checks_send_no_key_or_token(no_proxy):
    """The real request function, against a local server that records what it gets."""
    received = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", 0))
            received.append(
                (self.command, self.path, dict(self.headers), self.rfile.read(length))
            )
            self.send_response(401)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"error": {"code": "missing_service_key"}}')

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_port}/v1/score"
        answer = deploy.http("POST", url, {}, 5)
    finally:
        server.shutdown()

    assert answer.status == 401
    assert answer.json() == {"error": {"code": "missing_service_key"}}
    ((method, path, headers, body),) = received
    assert (method, path, body) == ("POST", "/v1/score", b"{}")
    sent = {name.lower() for name in headers}
    assert not sent & {"authorization", "x-service-key", "x-admin-key", "cookie"}


def test_no_answer_is_reported_not_raised(no_proxy):
    answer = deploy.http("GET", "http://127.0.0.1:9/healthz", None, 2)

    assert answer.status is None
    assert answer.error


# Against PostgreSQL, as a hosted database's own user


def test_the_owner_check_passes_for_a_user_like_renders(hosted_database, capsys):
    admin = hosted_database()

    deploy.check_owner(deploy._psycopg_connect, admin)

    out = capsys.readouterr().out
    assert "Superuser: no" in out
    assert "Can create roles: yes" in out
    assert "Can create databases: no" in out
    assert "pgvector available: yes" in out


def test_the_role_check_passes_after_the_setup_and_fails_with_a_wrong_password(
    hosted_database, capsys
):
    admin = hosted_database(
        roles=[role for role, _, _ in deploy.ROLES], extensions=("vector",)
    )
    migrate_audit(
        admin,
        PASSWORDS["AUDIT_GATEWAY_DB_PASSWORD"],
        PASSWORDS["AUDIT_READER_DB_PASSWORD"],
    )
    migrate_rag(admin, PASSWORDS["RAG_DB_PASSWORD"])
    migrate_approvals(admin, PASSWORDS["APPROVAL_DB_PASSWORD"])

    deploy.check_roles(deploy._psycopg_connect, admin, PASSWORDS)
    out = capsys.readouterr().out
    assert out.count("logs in, and is no superuser and cannot create roles") == 4

    with pytest.raises(deploy.Failed, match="rag_service cannot log in"):
        deploy.check_roles(
            deploy._psycopg_connect,
            admin,
            {**PASSWORDS, "RAG_DB_PASSWORD": "not-the-password-0123"},
        )


# env --update


def test_update_adds_only_the_missing_settings_and_keeps_every_value(tmp_path, capsys):
    full = deploy.ENV_TEMPLATE.format(**PASSWORDS)
    before = full[: full.index("\n# For the Deploy workflow")] + "\n"
    before = before.replace(
        f"{deploy.EXTERNAL_URL}=\n", f"{deploy.EXTERNAL_URL}={EXTERNAL}\n"
    )
    (tmp_path / ".env.render").write_text(before, encoding="utf-8")

    assert run(tmp_path, "env", "--update") == 0

    after = (tmp_path / ".env.render").read_text(encoding="utf-8")
    assert after.startswith(before)
    added = after[len(before) :]
    assert "# For the Deploy workflow (US-11a.4)." in added
    assert "# Each service's ID on Render" in added
    assert re.findall(r"^([A-Z_]+)=$", added, flags=re.MULTILINE) == [
        deploy.API_KEY,
        *(service.id_setting for service in deploy.SERVICES),
    ]
    assert "Added 8 setting(s)" in capsys.readouterr().out

    assert run(tmp_path, "env", "--update") == 0
    assert (tmp_path / ".env.render").read_text(encoding="utf-8") == after
    assert "already has every setting" in capsys.readouterr().out


def test_update_needs_the_file(tmp_path, capsys):
    assert run(tmp_path, "env", "--update") == 1
    assert "Run without --update" in capsys.readouterr().err


# github

API_KEY_VALUE = "rnd_ExampleDeployOnlyKey0123456789"
IDS = {
    service.id_setting: f"srv-{service.name.removeprefix('agentsentinel-').replace('-', '')}0"
    for service in deploy.SERVICES
}
CI = {**SETTINGS, deploy.API_KEY: API_KEY_VALUE, **IDS}
ENVIRONMENT = "repos/olumafecode/agentsentinel/environments/public-demo"
POLICIES = ("gh", "api", f"{ENVIRONMENT}/deployment-branch-policies")


def test_github_makes_the_environment_open_to_main_then_sets_secrets_and_variables(
    root, capsys
):
    write_settings(root, CI)
    shell = FakeShell(outputs={POLICIES: '{"total_count": 0, "branch_policies": []}'})

    assert run(root, "github", shell=shell) == 0

    commands = [args for args, _ in shell.calls]
    assert commands[:4] == [
        ["gh", "auth", "status"],
        ["gh", "api", "--method", "PUT", ENVIRONMENT, "--input", "-"],
        list(POLICIES),
        [
            "gh",
            "api",
            "--method",
            "POST",
            f"{ENVIRONMENT}/deployment-branch-policies",
            "-f",
            "name=main",
            "-f",
            "type=branch",
        ],
    ]
    assert json.loads(shell.inputs[1]) == {
        "deployment_branch_policy": {
            "protected_branches": False,
            "custom_branch_policies": True,
        }
    }
    count = len(deploy.CI_SECRETS)
    secrets = commands[4 : 4 + count]
    assert [args[:3] for args in secrets] == [["gh", "secret", "set"]] * count
    assert [args[3] for args in secrets] == list(deploy.CI_SECRETS)
    for args, given in zip(secrets, shell.inputs[4 : 4 + count], strict=True):
        assert args[4:] == [
            "--env",
            "public-demo",
            "--repo",
            "olumafecode/agentsentinel",
        ]
        assert given == CI[args[3]]
    variables = commands[4 + count :]
    assert {args[3]: args[-1] for args in variables} == IDS
    out = capsys.readouterr().out
    assert all(CI[name] not in out for name in deploy.CI_SECRETS)
    assert f"{count} secrets and 7 variables" in out


def test_github_adds_the_main_policy_only_once(root):
    write_settings(root, CI)
    shell = FakeShell(outputs={POLICIES: '{"branch_policies": [{"name": "main"}]}'})

    assert run(root, "github", shell=shell) == 0
    assert not any("POST" in args for args, _ in shell.calls)


def test_github_passes_on_an_address_render_changed(root):
    moved = "https://agentsentinel-opa-x1y2.onrender.com"
    write_settings(root, {**CI, "RENDER_OPA_URL": moved})
    shell = FakeShell(outputs={POLICIES: '{"branch_policies": []}'})

    assert run(root, "github", shell=shell) == 0
    variables = {args[3]: args[-1] for args, _ in shell.calls if args[1] == "variable"}
    assert variables == {**IDS, "RENDER_OPA_URL": moved}


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({deploy.API_KEY: ""}, "RENDER_API_KEY is not set"),
        ({"RENDER_BANK_ID": ""}, "RENDER_BANK_ID is not set"),
        ({"RENDER_BANK_ID": "agentsentinel-demo-bank"}, "starts srv-"),
        ({"SESSION_TOKEN_KEY": "short"}, "SESSION_TOKEN_KEY must be at least 16"),
    ],
)
def test_github_checks_every_setting_before_changing_anything(
    root, capsys, change, message
):
    write_settings(root, {**CI, **change})
    shell = FakeShell()

    assert run(root, "github", shell=shell) == 2
    assert shell.calls == []
    assert message in capsys.readouterr().err


def test_github_needs_gh_signed_in(root, capsys):
    write_settings(root, CI)
    shell = FakeShell(codes=[1])

    assert run(root, "github", shell=shell) == 1
    assert len(shell.calls) == 1
    assert "gh auth login" in capsys.readouterr().err


def test_github_needs_gh(root, capsys):
    write_settings(root, CI)

    assert run(root, "github", which=lambda tool: None) == 2
    assert "gh, GitHub's command line, not found" in capsys.readouterr().err


def test_a_failed_gh_command_stops_without_showing_the_secret(root, capsys):
    write_settings(root, CI)
    shell = FakeShell(
        codes=[0, 0, 0, 0, 1], outputs={POLICIES: '{"branch_policies": []}'}
    )

    assert run(root, "github", shell=shell) == 1
    err = capsys.readouterr().err
    assert "gh secret set failed" in err
    assert all(CI[name] not in err for name in deploy.CI_SECRETS)


# release

IMAGES = {
    "agentsentinel-gateway": "sentinel-gateway",
    "agentsentinel-dashboard": "dashboard",
    "agentsentinel-opa": "opa",
    "agentsentinel-risk-engine": "risk-engine",
    "agentsentinel-rag-service": "rag-service",
    "agentsentinel-approval-service": "approval-service",
    "agentsentinel-demo-bank": "demo-bank-api",
}


class FakeRender:
    """Render's API: each deploy goes through ``statuses``, ending on the last."""

    def __init__(self, statuses=None, starts=None):
        self.calls = []
        self.statuses = {key: list(value) for key, value in (statuses or {}).items()}
        self.starts = starts or {}

    def __call__(self, key, method, path, body=None):
        self.calls.append((key, method, path, body))
        service = path.split("/")[2]
        if method == "POST":
            return self.starts.get(
                service,
                deploy.Response(
                    201, json.dumps({"id": f"dep-{service}", "status": "created"})
                ),
            )
        if "status=queued" in path:
            return deploy.Response(
                200, json.dumps([{"deploy": {"id": f"dep-queued-{service}"}}])
            )
        sequence = self.statuses.setdefault(service, ["update_in_progress", "live"])
        status = sequence.pop(0) if len(sequence) > 1 else sequence[0]
        return deploy.Response(
            200, json.dumps({"id": path.split("/")[-1], "status": status})
        )


def release(root, render, *extra, clock=None):
    write_settings(root, CI)
    return run(
        root,
        "release",
        "--tag",
        SHA,
        *extra,
        api=render,
        **({"clock": clock} if clock else {}),
    )


def test_release_deploys_each_services_image_at_the_commit_and_waits_until_live(
    root, capsys
):
    render = FakeRender()

    assert release(root, render) == 0

    started = {path: body for _, method, path, body in render.calls if method == "POST"}
    assert started == {
        f"/services/{IDS[service.id_setting]}/deploys": {
            "clearCache": "do_not_clear",
            "imageUrl": f"{deploy.REGISTRY}/{IMAGES[service.name]}:{SHA}",
        }
        for service in deploy.SERVICES
    }
    assert {key for key, *_ in render.calls} == {API_KEY_VALUE}
    polled = {path for _, method, path, _ in render.calls if method == "GET"}
    assert polled == {
        f"/services/{IDS[service.id_setting]}/deploys/dep-{IDS[service.id_setting]}"
        for service in deploy.SERVICES
    }
    out = capsys.readouterr().out
    assert out.count(" is live") == 7
    assert f"Every service runs the images tagged {SHA}." in out


def test_the_images_are_the_ones_the_blueprint_names():
    assert {
        name: url.removeprefix(f"{deploy.REGISTRY}/")
        for name, url in deploy.blueprint_images(ROOT / deploy.BLUEPRINT).items()
    } == IMAGES


def test_a_deploy_queued_behind_another_is_found_and_followed(root):
    queued = IDS["RENDER_GATEWAY_ID"]
    render = FakeRender(starts={queued: deploy.Response(202, "")})

    assert release(root, render) == 0
    assert (
        API_KEY_VALUE,
        "GET",
        f"/services/{queued}/deploys?status=queued&limit=1",
        None,
    ) in render.calls
    assert any(
        path == f"/services/{queued}/deploys/dep-queued-{queued}"
        for _, _, path, _ in render.calls
    )


def test_a_deploy_that_fails_is_named(root, capsys):
    gateway = IDS["RENDER_GATEWAY_ID"]
    render = FakeRender(statuses={gateway: ["update_in_progress", "update_failed"]})

    assert release(root, render) == 1
    err = capsys.readouterr().err
    assert "Gateway: the deploy ended update_failed" in err
    assert "Events page" in err


def test_a_deploy_that_never_goes_live_is_named(root, capsys):
    bank = IDS["RENDER_BANK_ID"]
    render = FakeRender(statuses={bank: ["update_in_progress"]})

    assert release(root, render, clock=itertools.count(step=60).__next__) == 1
    assert "Demo bank: still not live" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("status", "message"),
    [
        (401, "Render did not accept RENDER_API_KEY."),
        (403, "give it the Deploys: Run permission"),
        (404, "check RENDER_GATEWAY_ID"),
        (400, "Render answered HTTP 400. Deploying Gateway: invalid image URL"),
    ],
)
def test_render_refusing_a_deploy_says_why(root, capsys, status, message):
    gateway = IDS["RENDER_GATEWAY_ID"]
    answer = deploy.Response(status, json.dumps({"message": "invalid image URL"}))
    render = FakeRender(starts={gateway: answer})

    assert release(root, render) == 1
    assert message in capsys.readouterr().err


def test_release_checks_its_settings_before_calling_render(root, capsys):
    write_settings(root, {**CI, "RENDER_DASHBOARD_ID": "dashboard"})
    render = FakeRender()

    assert run(root, "release", "--tag", SHA, api=render) == 2
    assert render.calls == []
    assert "RENDER_DASHBOARD_ID must be the ID" in capsys.readouterr().err
    assert run(root, "release", "--tag", "main;", api=render) == 2


# smoke


def test_smoke_checks_the_deployment_then_runs_one_allow_and_one_block(root, capsys):
    internet, shell = Internet(), FakeShell()

    assert run(root, "smoke", "--tag", SHA, send=internet, shell=shell) == 0

    assert internet.calls
    ((args, env),) = shell.calls
    image = f"{deploy.REGISTRY}/banking-agent:{SHA}"
    assert args[:12] == ["docker", "run", "--rm", "--pull", "always", *deploy.HARDENED]
    assert args[args.index(image) :] == [image, "run", "UC-01", "UC-04"]
    assert env == {
        "GATEWAY_URL": "https://agentsentinel-gateway.onrender.com",
        "VERA_AGENT_KEY": PASSWORDS["VERA_AGENT_KEY"],
        "SESSION_TOKEN_KEY": PASSWORDS["SESSION_TOKEN_KEY"],
        "APPROVAL_SERVICE_URL": "https://agentsentinel-approval-service.onrender.com",
        "SCENARIO_ADMIN_ID": "USRASA001",
        "SCENARIO_ADMIN_PASSWORD": PASSWORDS["STAFF_PASSWORD_USRASA001"],
    }
    assert [args[i + 1] for i, part in enumerate(args) if part == "-e"] == list(env)
    for name in ("VERA_AGENT_KEY", "SESSION_TOKEN_KEY", "SCENARIO_ADMIN_PASSWORD"):
        assert all(env[name] not in part for part in args)
    out = capsys.readouterr().out
    assert "Every check passed." in out
    assert "The smoke test passed: health, one ALLOW and one BLOCK." in out


def test_smoke_runs_no_scenario_when_the_check_fails(root):
    url = "https://agentsentinel-demo-bank.onrender.com/v1/tools/issue_refund"
    internet = Internet(changes={("POST", url): ok({"refund_id": "RFD-1"})})
    shell = FakeShell()

    assert run(root, "smoke", send=internet, shell=shell) == 1
    assert shell.calls == []


def test_a_failed_scenario_fails_the_smoke_test(root, capsys):
    shell = FakeShell(codes=[1])

    assert run(root, "smoke", "--tag", SHA, shell=shell) == 1
    assert "did not pass through the public gateway" in capsys.readouterr().err


def test_the_smoke_scenarios_are_vera_s_allow_and_block_scenarios():
    from banking_agent.scenarios import load_scenarios

    scenarios = {scenario.id: scenario for scenario in load_scenarios()}
    decisions = {
        call.expect.decision.value
        for scenario_id in deploy.SMOKE_SCENARIOS
        for turn in scenarios[scenario_id].turns
        for call in turn.calls
    }
    assert all(scenarios[s].status == "active" for s in deploy.SMOKE_SCENARIOS)
    assert decisions == {"ALLOW", "BLOCK"}


def test_a_render_api_call_carries_the_key_and_json(no_proxy, monkeypatch):
    """The real function, against a local server standing in for api.render.com."""
    received = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", 0))
            received.append((self.path, dict(self.headers), self.rfile.read(length)))
            self.send_response(201)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"id": "dep-example", "status": "created"}')

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(
        deploy, "RENDER_API", f"http://127.0.0.1:{server.server_port}/v1"
    )
    try:
        body = {"clearCache": "do_not_clear", "imageUrl": "ghcr.io/x/y:1"}
        answer = deploy.render_api(
            API_KEY_VALUE, "POST", "/services/srv-1/deploys", body
        )
    finally:
        server.shutdown()

    assert answer.status == 201
    assert answer.json() == {"id": "dep-example", "status": "created"}
    ((path, headers, sent),) = received
    headers = {name.lower(): value for name, value in headers.items()}
    assert path == "/v1/services/srv-1/deploys"
    assert headers["authorization"] == f"Bearer {API_KEY_VALUE}"
    assert headers["accept"] == "application/json"
    assert headers["content-type"] == "application/json"
    assert json.loads(sent) == body
