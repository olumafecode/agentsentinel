"""The Deploy workflow deploys only a commit whose images were pushed from main and on
which CI passed, runs the database setup, the deploy and the smoke test in that order,
and gives each step only the settings render/deploy.py needs for it (US-11a.4).
"""

import importlib.util
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
DEPLOY = yaml.safe_load((WORKFLOWS / "deploy.yml").read_text(encoding="utf-8"))
IMAGES = yaml.safe_load((WORKFLOWS / "images.yml").read_text(encoding="utf-8"))
CI = yaml.safe_load((WORKFLOWS / "ci.yml").read_text(encoding="utf-8"))

spec = importlib.util.spec_from_file_location("deploy", ROOT / "render" / "deploy.py")
deploy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deploy)

(JOB,) = DEPLOY["jobs"].values()
STEPS = {step.get("name", step.get("uses")): step for step in JOB["steps"]}
ORDER = list(STEPS)
REFERENCE = re.compile(r"^\$\{\{ (secrets|vars)\.([A-Z][A-Z0-9_]*) \}\}$")


def trigger(workflow: dict) -> dict:
    """The ``on`` block, which PyYAML reads as the key True."""
    return workflow.get("on", workflow.get(True))


def settings(step: str) -> dict[str, tuple[str, str]]:
    """Each setting a step gets, as (secrets or vars, name)."""
    found = {}
    for key, value in STEPS[step].get("env", {}).items():
        match = REFERENCE.match(value)
        assert match, (step, key, value)
        found[key] = match.groups()
    return found


def test_it_runs_after_images_from_main_pushed_successfully():
    assert trigger(DEPLOY) == {
        "workflow_run": {
            "workflows": [IMAGES["name"]],
            "types": ["completed"],
            "branches": ["main"],
        }
    }
    assert IMAGES["name"] == "Images"
    assert JOB["if"] == (
        "github.event.workflow_run.conclusion == 'success' "
        "&& github.event.workflow_run.event == 'push'"
    )


def test_it_deploys_the_commit_whose_images_were_pushed():
    sha = "${{ github.event.workflow_run.head_sha }}"

    assert JOB["env"] == {"SHA": sha}
    assert STEPS["actions/checkout@v4"]["with"] == {"ref": sha}
    for step in ("Set up the database", "Deploy the commit's images", "Smoke test"):
        assert STEPS[step]["run"].endswith('--tag "$SHA"')


def test_it_waits_for_ci_on_the_same_commit_before_anything_else():
    wait = STEPS["Wait for CI to pass on this commit"]["run"]

    assert ORDER.index("Wait for CI to pass on this commit") == 1
    assert "--workflow ci.yml" in wait
    assert '--commit "$SHA"' in wait
    assert '"completed success") echo' in wait
    assert CI["name"] == "CI"
    assert trigger(CI)["push"] == {"branches": ["main"]}


def test_the_database_is_set_up_before_the_images_are_deployed_then_smoke_tested():
    steps = [
        "Log in to GitHub Container Registry",
        "Set up the database",
        "Deploy the commit's images",
        "Smoke test",
    ]

    assert [ORDER.index(step) for step in steps] == sorted(
        ORDER.index(step) for step in steps
    )
    assert STEPS["Set up the database"]["run"].startswith(
        "python render/deploy.py database"
    )
    assert STEPS["Deploy the commit's images"]["run"].startswith(
        "python render/deploy.py release"
    )
    assert STEPS["Smoke test"]["run"].startswith("python render/deploy.py smoke")


def test_each_step_gets_only_the_settings_its_command_needs():
    assert settings("Set up the database") == {
        name: ("secrets", name) for name in deploy.DATABASE_SETTINGS
    }
    assert settings("Deploy the commit's images") == {
        deploy.API_KEY: ("secrets", deploy.API_KEY),
        **{name: ("vars", name) for name in deploy.CI_VARIABLES},
    }
    assert settings("Smoke test") == {
        **{name: ("secrets", name) for name in deploy.SMOKE_SETTINGS},
        **{name: ("vars", name) for name in deploy.ADDRESS_SETTINGS},
    }


def test_every_secret_and_variable_it_reads_is_one_render_deploy_py_puts_in_github():
    steps = [
        step
        for step in STEPS
        if STEPS[step].get("env") and step != "Wait for CI to pass on this commit"
    ]
    used = {reference for step in steps for reference in settings(step).values()}

    assert {name for kind, name in used if kind == "secrets"} == set(deploy.CI_SECRETS)
    assert {name for kind, name in used if kind == "vars"} == {
        *deploy.CI_VARIABLES,
        *deploy.ADDRESS_SETTINGS,
    }


def test_its_settings_come_from_the_environment_only_main_may_deploy_from():
    assert JOB["environment"] == {
        "name": deploy.GITHUB_ENVIRONMENT,
        "url": "https://agentsentinel-dashboard.onrender.com",
    }
    assert JOB["permissions"] == {
        "contents": "read",
        "packages": "read",
        "actions": "read",
    }
    assert DEPLOY["permissions"] == {"contents": "read"}


def test_deployments_take_turns():
    assert DEPLOY["concurrency"] == {
        "group": "deploy-public-demo",
        "cancel-in-progress": False,
    }


def test_the_script_s_packages_are_pinned_as_everywhere_else():
    pinned = (ROOT / "render" / "requirements.txt").read_text(encoding="utf-8")
    development = (ROOT / "requirements-dev.txt").read_text(encoding="utf-8")
    audit = (ROOT / "services" / "audit-service" / "requirements.txt").read_text(
        encoding="utf-8"
    )
    lines = [line for line in pinned.splitlines() if line and not line.startswith("#")]

    psycopg, pyyaml = lines
    assert psycopg.startswith("psycopg[binary]==")
    assert pyyaml.startswith("pyyaml==")
    assert psycopg in audit.splitlines()
    assert pyyaml in development.splitlines()
    assert (
        STEPS["Install the deploy script's packages"]["run"]
        == "pip install -r render/requirements.txt"
    )


def test_the_dashboard_image_carries_the_commit_it_was_built_from():
    """For the build in the dashboard's footer (US-11a.5)."""
    build = next(
        step for step in IMAGES["jobs"]["image"]["steps"] if step.get("name") == "Build"
    )
    dockerfile = (ROOT / "apps" / "dashboard" / "Dockerfile").read_text("utf-8")
    lines = [
        line for line in dockerfile.splitlines() if line and not line.startswith("#")
    ]

    assert build["with"]["build-args"] == (
        "${{ matrix.name == 'dashboard' && github.event_name == 'push' && "
        "format('BUILD_SHA={0}', github.sha) || '' }}"
    )
    assert 'ARG BUILD_SHA=""' in lines
    assert "ENV BUILD_SHA=${BUILD_SHA}" in lines
    assert lines.index('ARG BUILD_SHA=""') > lines.index("USER 10001")
