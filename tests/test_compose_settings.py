"""docker-compose.yml, .env.example and the .env generator agree with each other (US-20)."""

import importlib.util
import re
from pathlib import Path

import yaml

from dashboard.health import TIMEOUT_SECONDS as PANEL_SECONDS
from sentinel_telemetry.readiness import ANSWER_SECONDS

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
OBSERVABILITY = yaml.safe_load(
    (ROOT / "docker-compose.observability.yml").read_text(encoding="utf-8")
)
LIVE = yaml.safe_load((ROOT / "docker-compose.live.yml").read_text(encoding="utf-8"))
AGENTDOJO = yaml.safe_load(
    (ROOT / "docker-compose.agentdojo.yml").read_text(encoding="utf-8")
)
IMAGES_WORKFLOW = (ROOT / ".github" / "workflows" / "images.yml").read_text(
    encoding="utf-8"
)
DEPENDABOT = (ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8")
DOCKERFILES = sorted(
    path.relative_to(ROOT).as_posix()
    for folder in ("apps", "services", "policies")
    for path in (ROOT / folder).rglob("Dockerfile")
)
EXAMPLE = (ROOT / ".env.example").read_text(encoding="utf-8")
SETTINGS = re.findall(r"^([A-Z][A-Z0-9_]*)=", EXAMPLE, flags=re.MULTILINE)
OPTIONAL = {"GROQ_API_KEY"}
"""Settings the person fills in, such as a provider's key; the stack runs without them."""

spec = importlib.util.spec_from_file_location(
    "make_env", ROOT / "tools" / "dev" / "make_env.py"
)
make_env = importlib.util.module_from_spec(spec)
spec.loader.exec_module(make_env)


def test_compose_uses_every_setting_in_the_example_and_no_other():
    used = set(re.findall(r"\$\{([A-Z][A-Z0-9_]*)", COMPOSE))

    assert used == set(SETTINGS)


def test_the_example_values_are_placeholders_that_no_service_accepts():
    values = dict(re.findall(r"^([A-Z][A-Z0-9_]*)=(.*)$", EXAMPLE, flags=re.MULTILINE))

    assert {value for name, value in values.items() if name not in OPTIONAL} == {
        "replace-me"
    }
    assert {name: values[name] for name in OPTIONAL} == dict.fromkeys(OPTIONAL, "")


def test_an_optional_setting_has_a_default_in_compose():
    for name in OPTIONAL:
        assert f"${{{name}:-}}" in COMPOSE
        assert f"${{{name}:?" not in COMPOSE


def test_the_generator_fills_every_setting_with_a_long_random_value(tmp_path):
    output = tmp_path / ".env"

    assert make_env.main(["--output", str(output)]) == 0

    written = dict(
        line.split("=", 1)
        for line in output.read_text(encoding="utf-8").splitlines()
        if re.match(r"^[A-Z]", line)
    )
    generated = {name: value for name, value in written.items() if name not in OPTIONAL}
    assert list(written) == SETTINGS
    assert all(len(value) >= 32 for value in generated.values())
    assert all(re.fullmatch(r"[A-Za-z0-9_-]+", value) for value in generated.values())
    assert len(set(generated.values())) == len(generated)
    assert {name: written[name] for name in OPTIONAL} == dict.fromkeys(OPTIONAL, "")


def test_the_generator_never_overwrites_an_existing_file(tmp_path, capsys):
    output = tmp_path / ".env"
    output.write_text("KEEP=me\n", encoding="utf-8")

    assert make_env.main(["--output", str(output)]) == 1
    assert output.read_text(encoding="utf-8") == "KEEP=me\n"
    assert "--force" in capsys.readouterr().err
    assert make_env.main(["--output", str(output), "--force"]) == 0


def test_the_generator_adds_only_the_missing_settings_to_an_existing_file(
    tmp_path, capsys
):
    output = tmp_path / ".env"
    assert make_env.main(["--output", str(output)]) == 0
    full = output.read_text(encoding="utf-8")
    kept = "\n".join(
        line
        for line in full.splitlines()
        if not line.startswith(("APPROVAL_", "STAFF_"))
    )
    output.write_text(kept + "\n", encoding="utf-8")

    assert make_env.main(["--output", str(output), "--update"]) == 0
    assert "Added 8 setting(s)" in capsys.readouterr().out
    updated = output.read_text(encoding="utf-8")
    written = dict(
        line.split("=", 1) for line in updated.splitlines() if re.match(r"^[A-Z]", line)
    )
    before = dict(
        line.split("=", 1) for line in kept.splitlines() if re.match(r"^[A-Z]", line)
    )
    assert updated.startswith(kept)
    assert set(written) == set(SETTINGS)
    assert {name: written[name] for name in before} == before
    assert all(len(written[name]) >= 32 for name in set(written) - set(before))

    assert make_env.main(["--output", str(output), "--update"]) == 0
    assert "already has every setting" in capsys.readouterr().out
    assert output.read_text(encoding="utf-8") == updated


def test_the_generator_updates_only_a_file_that_exists(tmp_path):
    assert make_env.main(["--output", str(tmp_path / ".env"), "--update"]) == 1
    assert not (tmp_path / ".env").exists()


def test_every_dockerfile_is_built_scanned_and_watched():
    assert len(DOCKERFILES) == 9
    for dockerfile in DOCKERFILES:
        assert f"dockerfile: {dockerfile}" in IMAGES_WORKFLOW, dockerfile
        assert f"dockerfile: {dockerfile}" in COMPOSE, dockerfile
        assert f'"/{dockerfile.rsplit("/", 1)[0]}"' in DEPENDABOT, dockerfile


def test_every_service_image_is_built_from_this_repository_except_postgres():
    pulled = re.findall(
        r"^    image: (?!agentsentinel/)(\S+)$", COMPOSE, flags=re.MULTILINE
    )

    assert [image.split(":")[0] for image in pulled] == ["pgvector/pgvector"]


def test_a_service_says_what_is_missing_before_whoever_asks_gives_up():
    """The gateway and the dashboard ask others whether they are ready. Their own
    answer must come before the health check stops waiting for it (US-09.5). The
    Kubernetes probes wait at least as long (test_kubernetes_manifests.py)."""
    services = yaml.safe_load(COMPOSE)["services"]

    for name in ("gateway", "dashboard"):
        check = " ".join(services[name]["healthcheck"]["test"])
        (waits,) = re.findall(r"/readyz', timeout=(\d+)", check)
        assert float(waits) > ANSWER_SECONDS, name
    assert PANEL_SECONDS > ANSWER_SECONDS


def test_grafana_hears_from_every_service_that_measures_itself():
    """docker-compose.observability.yml (US-09.1, ADR-029) names each service by the
    name the service gives itself in its traces."""
    traced = {
        name
        for folder in ("apps", "services")
        for path in (ROOT / folder).glob("*/src/*/main.py")
        for name in re.findall(
            r'telemetry = start\(\s*"([a-z-]+)"', path.read_text(encoding="utf-8")
        )
    }
    added = OBSERVABILITY["services"]

    assert len(traced) == 6
    assert set(added) == traced | {"observability"}
    assert traced <= set(yaml.safe_load(COMPOSE)["services"])
    for name in traced:
        assert added[name] == {
            "environment": {
                "OTEL_EXPORTER_OTLP_ENDPOINT": "http://observability:4318",
                "OTEL_METRIC_EXPORT_INTERVAL": "10000",
            }
        }


def test_grafana_has_a_fixed_version_and_is_reachable_only_from_this_machine():
    grafana = OBSERVABILITY["services"]["observability"]

    assert re.fullmatch(r"grafana/otel-lgtm:\d+\.\d+\.\d+", grafana["image"])
    assert grafana["ports"] == ["127.0.0.1:3000:3000"]


def test_grafana_loads_the_dashboard_and_opens_on_it():
    grafana = OBSERVABILITY["services"]["observability"]
    mounted = {
        target: ROOT / source
        for source, target, mode in (volume.split(":") for volume in grafana["volumes"])
        if mode == "ro"
    }
    home = grafana["environment"]["GF_DASHBOARDS_DEFAULT_HOME_DASHBOARD_PATH"]
    provisioning = "/otel-lgtm/grafana/conf/provisioning/dashboards/agentsentinel.yaml"
    (provider,) = yaml.safe_load(mounted[provisioning].read_text(encoding="utf-8"))[
        "providers"
    ]

    assert len(mounted) == len(grafana["volumes"]) == 2
    assert mounted[home].name == "agentsentinel-operations.json"
    assert mounted[home].is_file()
    assert home.startswith(provider["options"]["path"] + "/")


def test_nothing_is_recorded_unless_the_observability_file_is_used():
    deployments = [
        ROOT / "docker-compose.yml",
        *(ROOT / "k8s").rglob("*.yaml"),
        *(ROOT / "render").glob("*.yaml"),
        *(ROOT / "render").glob("*.py"),
        *(ROOT / name for name in DOCKERFILES),
    ]

    assert len(deployments) > 20
    for path in deployments:
        assert "OTEL_" not in path.read_text(encoding="utf-8"), path


def test_opentelemetrys_packages_have_one_version_everywhere():
    """The SDK and the exporter work only with the API of their own version (ADR-029)."""
    pins = {}
    for path in ROOT.glob("*/*/requirements.txt"):
        found = re.findall(
            r"^opentelemetry-(\S+)==(\S+)$",
            path.read_text(encoding="utf-8"),
            flags=re.MULTILINE,
        )
        if found:
            pins[path.parent.name] = dict(found)

    assert len(pins) == 6
    for service, versions in pins.items():
        assert set(versions) == {"api", "sdk", "exporter-otlp-proto-http"}, service
    assert len({pin for versions in pins.values() for pin in versions.values()}) == 1


def test_dependabot_updates_a_package_in_every_service_at_once():
    """It watches only the root, whose requirements-dev.txt includes each service's
    requirements.txt, so no pull request changes one service and not the others. All
    the updates come in one pull request, so they are tested and deployed once."""
    pip = next(
        entry
        for entry in yaml.safe_load(DEPENDABOT)["updates"]
        if entry["package-ecosystem"] == "pip"
    )
    development = (ROOT / "requirements-dev.txt").read_text(encoding="utf-8")
    services = {
        path.relative_to(ROOT).as_posix()
        for folder in ("apps", "services")
        for path in (ROOT / folder).glob("*/requirements.txt")
    }

    assert pip["directory"] == "/"
    assert "directories" not in pip
    assert pip["groups"] == {"python-packages": {"patterns": ["*"]}}
    assert services == set(re.findall(r"^-r (\S+)$", development, flags=re.MULTILINE))


def test_only_the_live_file_gives_vera_a_language_model():
    """Without docker-compose.live.yml (US-24, ADR-030) Vera follows the script and
    holds no model key. With it, VERA_MODE is the one setting that switches her back."""
    scripted = yaml.safe_load(COMPOSE)["services"]["vera"]
    added = LIVE["services"]["vera"]

    assert set(LIVE["services"]) == {"vera"}
    assert not {"VERA_MODE", "GROQ_API_KEY"} & set(scripted["environment"])
    assert added["environment"] == {
        "VERA_MODE": "${VERA_MODE:-live}",
        "GROQ_API_KEY": "${GROQ_API_KEY:-}",
        "VERA_RUNS_FOLDER": "/runs",
    }
    [volume] = added["volumes"]
    source, target = volume.split(":")
    assert target == added["environment"]["VERA_RUNS_FOLDER"]
    assert (ROOT / source / "README.md").is_file(), "so the folder is in every checkout"
    assert "docker-compose.live.yml config --quiet" in IMAGES_WORKFLOW


def test_the_benchmark_stands_on_its_own():
    """docker-compose.agentdojo.yml (US-25, ADR-032) shares nothing with the stack: its
    own project name, no secret but the language model's key, and no port."""
    [(name, service)] = AGENTDOJO["services"].items()

    assert (name, AGENTDOJO["name"]) == ("agentdojo", "agentsentinel-agentdojo")
    assert name not in yaml.safe_load(COMPOSE)["services"]
    assert service["environment"] == {
        "GROQ_API_KEY": "${GROQ_API_KEY:-}",
        "AGENTDOJO_RUNS": "/runs",
    }
    assert "ports" not in service
    assert service["read_only"] is True
    assert service["cap_drop"] == ["ALL"]
    [volume] = service["volumes"]
    source, target = volume.split(":")
    assert target == "/runs"
    assert (ROOT / source / "README.md").is_file(), "so the folder is in every checkout"


def test_the_policy_is_tested_with_the_opa_that_runs_it():
    """The version in the image we deploy, in CI, in the README's instructions and in the
    AgentDojo image."""
    files = {
        "policies/opa/Dockerfile": r"^FROM openpolicyagent/opa:([\d.]+)-static AS opa$",
        "ml/evaluation/agentdojo/Dockerfile": (
            r"^FROM openpolicyagent/opa:([\d.]+)-static AS opa$"
        ),
        ".github/workflows/ci.yml": (
            r"uses: open-policy-agent/setup-opa@.*\n +with:\n +version: ([\d.]+)$"
        ),
        "policies/opa/README.md": r"^Install OPA ([\d.]+), the version in the Dockerfile",
    }
    versions = {
        path: re.search(
            pattern, (ROOT / path).read_text(encoding="utf-8"), flags=re.MULTILINE
        )[1]
        for path, pattern in files.items()
    }

    assert len(set(versions.values())) == 1, versions
