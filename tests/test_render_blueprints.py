"""The Render Blueprints run what docker-compose.yml runs, configured the same way,
with no secret in the repository (US-11a.3, ADR-009, ADR-027).

Render checks a Blueprint against its schema only when one is created or synced, so
these tests check what the schema cannot: that each service gets the settings Compose
gives it, that every key is shared by the two services that need it, and that every
service has the image, port and health check its Dockerfile gives it.
"""

import importlib.util
import re
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
RENDER = ROOT / "render"
DATABASE_BLUEPRINT = yaml.safe_load(
    (RENDER / "database.render.yaml").read_text(encoding="utf-8")
)
SERVICES_BLUEPRINT = yaml.safe_load(
    (RENDER / "services.render.yaml").read_text(encoding="utf-8")
)
COMPOSE = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
IMAGES = yaml.safe_load(
    (ROOT / ".github" / "workflows" / "images.yml").read_text(encoding="utf-8")
)

spec = importlib.util.spec_from_file_location("deploy", RENDER / "deploy.py")
deploy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deploy)

(DATABASE,) = DATABASE_BLUEPRINT["databases"]
SERVICES = {service["name"]: service for service in SERVICES_BLUEPRINT["services"]}
COMPOSE_TO_RENDER = {
    "opa": "agentsentinel-opa",
    "demo-bank": "agentsentinel-demo-bank",
    "risk-engine": "agentsentinel-risk-engine",
    "rag-service": "agentsentinel-rag-service",
    "approval-service": "agentsentinel-approval-service",
    "gateway": "agentsentinel-gateway",
    "dashboard": "agentsentinel-dashboard",
}
"""Compose's long-running services. Its setup jobs run from render/deploy.py, since
free services cannot run one-off jobs (ADR-009), and Vera is not a service."""
LEFT_OUT = {
    "agentsentinel-demo-bank": {"DEMO_ADMIN_KEY"},
    "agentsentinel-dashboard": {"DASHBOARD_SECURE_COOKIES"},
}
"""Compose settings the public demo leaves out on purpose: the bank's reset endpoint
stays off, and the dashboard keeps its default, Secure cookies, behind HTTPS."""
IMAGE_DOCKERFILES = {
    entry["name"]: ROOT / entry["dockerfile"]
    for entry in IMAGES["jobs"]["image"]["strategy"]["matrix"]["include"]
}
SECRET = re.compile(r"KEY|TOKEN|PASSWORD|DATABASE_URL")


def settings(name: str) -> dict[str, dict]:
    return {variable["key"]: variable for variable in SERVICES[name]["envVars"]}


def image_name(service: dict) -> str:
    """The name the Images workflow pushes the service's image under."""
    url = service["image"]["url"]
    assert url.startswith(f"{deploy.REGISTRY}/"), url
    return url.removeprefix(f"{deploy.REGISTRY}/").split(":")[0]


def test_the_blueprints_hold_one_free_database_and_the_seven_services():
    assert set(DATABASE_BLUEPRINT) == {"databases"}
    assert set(SERVICES_BLUEPRINT) == {"services"}
    assert DATABASE["plan"] == "free"
    assert set(SERVICES) == set(COMPOSE_TO_RENDER.values())
    assert {service.name for service in deploy.SERVICES} == set(SERVICES)
    for service in SERVICES.values():
        assert service["type"] == "web"
        assert service["runtime"] == "image"
        assert service["plan"] == "free"


def test_everything_is_in_one_region():
    assert {DATABASE["region"]} | {s["region"] for s in SERVICES.values()} == {"ohio"}


def test_the_database_runs_the_postgresql_version_compose_runs():
    image = COMPOSE["services"]["postgres"]["image"]

    assert image.endswith(f"-pg{DATABASE['postgresMajorVersion']}")
    assert (
        DATABASE["databaseName"]
        == COMPOSE["services"]["postgres"]["environment"]["POSTGRES_DB"]
    )


def test_the_database_accepts_the_setup_from_anywhere_behind_its_password():
    assert DATABASE["ipAllowList"] == [
        {
            "source": "0.0.0.0/0",
            "description": "setup from GitHub Actions and the maintainers' machines",
        }
    ]


@pytest.mark.parametrize("compose_name", sorted(COMPOSE_TO_RENDER))
def test_each_service_runs_the_image_compose_runs_from_main(compose_name):
    service = SERVICES[COMPOSE_TO_RENDER[compose_name]]
    compose_dockerfile = COMPOSE["services"][compose_name].get("build", {}).get(
        "dockerfile"
    ) or next(
        entry["build"]["dockerfile"]
        for entry in COMPOSE["services"].values()
        if entry.get("image") == COMPOSE["services"][compose_name]["image"]
        and "build" in entry
    )

    assert IMAGE_DOCKERFILES[image_name(service)] == ROOT / compose_dockerfile
    assert service["image"]["url"].endswith(":main")
    assert service["image"]["creds"] == {
        "fromRegistryCreds": {"name": "ghcr-agentsentinel"}
    }


@pytest.mark.parametrize("name", sorted(SERVICES))
def test_render_routes_to_the_port_the_image_listens_on(name):
    dockerfile = IMAGE_DOCKERFILES[image_name(SERVICES[name])].read_text("utf-8")
    (port,) = re.findall(r"^EXPOSE (\d+)$", dockerfile, flags=re.MULTILINE)

    assert settings(name)["PORT"] == {"key": "PORT", "value": port}


@pytest.mark.parametrize("name", sorted(SERVICES))
def test_render_checks_only_whether_the_process_answers(name):
    """Render calls the health check every few seconds. A readiness path that calls
    other services would keep them all awake and use up the free hours."""
    (expected,) = [service.live for service in deploy.SERVICES if service.name == name]

    assert SERVICES[name]["healthCheckPath"] == expected
    assert "readyz" not in expected


@pytest.mark.parametrize("compose_name", sorted(COMPOSE_TO_RENDER))
def test_each_service_gets_the_settings_compose_gives_it(compose_name):
    name = COMPOSE_TO_RENDER[compose_name]
    compose = set(COMPOSE["services"][compose_name].get("environment") or {})

    assert set(settings(name)) - {"PORT"} == compose - LEFT_OUT.get(name, set())


def test_a_plain_value_is_the_one_compose_writes():
    for compose_name, name in COMPOSE_TO_RENDER.items():
        compose = COMPOSE["services"][compose_name].get("environment") or {}
        for key, variable in settings(name).items():
            if key != "PORT" and "value" in variable:
                assert variable["value"] == compose[key], (name, key)


def test_no_secret_is_written_into_a_blueprint():
    for name in SERVICES:
        for key, variable in settings(name).items():
            if SECRET.search(key):
                assert "value" not in variable, (name, key)
                assert (
                    variable.get("generateValue") is True
                    or variable.get("sync") is False
                    or variable.get("fromService", {}).get("envVarKey") == key
                ), (name, key)


def test_each_shared_key_is_made_once_by_the_service_that_checks_it():
    made = {
        key: name
        for name in SERVICES
        for key, variable in settings(name).items()
        if variable.get("generateValue") is True
    }
    copied = [
        (name, key, variable["fromService"])
        for name in SERVICES
        for key, variable in settings(name).items()
        if "fromService" in variable
        and variable["fromService"].get("envVarKey") != "RENDER_EXTERNAL_URL"
    ]

    assert made == {
        "OPA_TOKEN": "agentsentinel-opa",
        "EXECUTION_TOKEN_KEY": "agentsentinel-demo-bank",
        "RISK_ENGINE_KEY": "agentsentinel-risk-engine",
        "RAG_SERVICE_KEY": "agentsentinel-rag-service",
        "APPROVAL_SERVICE_KEY": "agentsentinel-approval-service",
        "STAFF_TOKEN_KEY": "agentsentinel-approval-service",
        "DASHBOARD_SESSION_KEY": "agentsentinel-dashboard",
    }
    assert sorted((name, key) for name, key, _ in copied) == [
        ("agentsentinel-gateway", "APPROVAL_SERVICE_KEY"),
        ("agentsentinel-gateway", "EXECUTION_TOKEN_KEY"),
        ("agentsentinel-gateway", "OPA_TOKEN"),
        ("agentsentinel-gateway", "RAG_SERVICE_KEY"),
        ("agentsentinel-gateway", "RISK_ENGINE_KEY"),
    ]
    for _, key, source in copied:
        assert source == {"type": "web", "name": made[key], "envVarKey": key}


def test_each_compose_key_shared_by_two_services_is_shared_on_render():
    """In Compose two services share a key by naming the same setting in .env."""
    holders: dict[str, set[str]] = {}
    for compose_name, name in COMPOSE_TO_RENDER.items():
        for key, value in (
            COMPOSE["services"][compose_name].get("environment") or {}
        ).items():
            for setting in re.findall(r"\$\{(\w+)", str(value)):
                if SECRET.search(key) and "DATABASE_URL" not in key:
                    holders.setdefault(setting, set()).add(name)
    shared = {setting: names for setting, names in holders.items() if len(names) > 1}

    assert shared == {
        "EXECUTION_TOKEN_KEY": {"agentsentinel-gateway", "agentsentinel-demo-bank"},
        "OPA_TOKEN": {"agentsentinel-gateway", "agentsentinel-opa"},
        "RISK_ENGINE_KEY": {"agentsentinel-gateway", "agentsentinel-risk-engine"},
        "RAG_SERVICE_KEY": {"agentsentinel-gateway", "agentsentinel-rag-service"},
        "APPROVAL_SERVICE_KEY": {
            "agentsentinel-gateway",
            "agentsentinel-approval-service",
        },
    }
    for setting, names in shared.items():
        sources = {
            "generated" if settings(name)[setting].get("generateValue") else "copied"
            for name in names
        }
        assert sources == {"generated", "copied"}, setting


@pytest.mark.parametrize("compose_name", sorted(COMPOSE_TO_RENDER))
def test_every_address_is_the_public_address_of_the_service_compose_points_at(
    compose_name,
):
    name = COMPOSE_TO_RENDER[compose_name]
    compose = COMPOSE["services"][compose_name].get("environment") or {}
    for key, value in compose.items():
        host = urlsplit(str(value)).hostname if str(value).startswith("http") else None
        if host is None:
            continue
        assert settings(name)[key] == {
            "key": key,
            "fromService": {
                "type": "web",
                "name": COMPOSE_TO_RENDER[host],
                "envVarKey": "RENDER_EXTERNAL_URL",
            },
        }, (name, key)


def test_the_settings_asked_for_are_the_ones_deploy_py_prints():
    asked = deploy.asked_for(RENDER / "services.render.yaml")

    assert asked == {
        "agentsentinel-rag-service": ["RAG_DATABASE_URL", "GROQ_API_KEY"],
        "agentsentinel-approval-service": ["APPROVAL_DATABASE_URL"],
        "agentsentinel-gateway": [
            "SESSION_TOKEN_KEY",
            "AGENT_KEYS",
            "AUDIT_DATABASE_URL",
        ],
        "agentsentinel-dashboard": ["AUDIT_READER_DATABASE_URL"],
    }
    database_urls = {url for _, _, url in deploy.ROLES}
    assert database_urls == {
        key for keys in asked.values() for key in keys if key.endswith("DATABASE_URL")
    }


def test_the_bank_reset_key_is_nowhere_on_render():
    text = (RENDER / "services.render.yaml").read_text(encoding="utf-8")

    assert "DEMO_ADMIN_KEY" not in re.sub(r"#.*", "", text)


def test_the_main_tag_is_pushed_from_main_after_the_scan_and_only_for_its_latest_commit():
    steps = IMAGES["jobs"]["image"]["steps"]
    names = [step.get("name") for step in steps]
    push = steps[names.index("Push")]

    assert names.index("Scan for critical vulnerabilities") < names.index("Push")
    assert (
        push["if"] == "github.event_name == 'push' && github.ref == 'refs/heads/main'"
    )
    assert (
        "MAIN_IMAGE=ghcr.io/${GITHUB_REPOSITORY,,}/${{ matrix.name }}:main"
        in steps[names.index("Image name")]["run"]
    )
    assert (
        '"$(git ls-remote origin refs/heads/main | cut -f1)" = "$GITHUB_SHA"'
        in push["run"]
    )
    assert push["run"].index('docker push "$IMAGE"') < push["run"].index(
        'docker push "$MAIN_IMAGE"'
    )
