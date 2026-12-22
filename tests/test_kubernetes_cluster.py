"""k8s/cluster.py runs the right commands in the right order, keeps every secret out of
the command line, and stops with a clear message when something is missing (US-23a.4).

The commands are recorded by a stand-in shell; nothing here needs Docker or a cluster.
"""

import base64
import importlib.util
import json
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

spec = importlib.util.spec_from_file_location("cluster", ROOT / "k8s" / "cluster.py")
cluster = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cluster)

KUBECTL = ["kubectl", "--context", "k3d-agentsentinel", "--namespace", "agentsentinel"]
AGENTSENTINEL_IMAGES = [
    "agentsentinel/audit-service:local",
    "agentsentinel/opa:local",
    "agentsentinel/demo-bank-api:local",
    "agentsentinel/risk-engine:local",
    "agentsentinel/rag-service:local",
    "agentsentinel/approval-service:local",
    "agentsentinel/sentinel-gateway:local",
    "agentsentinel/dashboard:local",
    "agentsentinel/banking-agent:local",
]
IMAGES = ["pgvector/pgvector:0.8.7-pg17", *AGENTSENTINEL_IMAGES]
IN_CLUSTER = "\n".join(f"docker.io/{image}" for image in IMAGES)
DEPLOYMENTS = "deployment.apps/dashboard\ndeployment.apps/gateway\n"
NODE = "k3d-agentsentinel-server-0"
CTR = [
    "docker",
    "exec",
    NODE,
    "ctr",
    "--namespace",
    "k8s.io",
    "images",
    "list",
    "--quiet",
]
READYZ = [*KUBECTL, "exec", "deployment/gateway", "--container", "gateway", "--"]
VERA_POD = "batch.kubernetes.io/job-name=vera"
RUNNING = json.dumps({"items": [{"status": {"phase": "Running"}}]})


def job(name, condition=None):
    status = (
        {"conditions": [{"type": condition, "status": "True"}]} if condition else {}
    )
    return {"metadata": {"name": name}, "status": status}


def jobs(*items):
    return json.dumps({"items": list(items)})


SETUP_DONE = jobs(
    job("approval-setup", "Complete"),
    job("audit-setup", "Complete"),
    job("rag-setup", "Complete"),
)


class FakeShell:
    """Answers each command from ``answers``, matched by the start of the command."""

    def __init__(self, answers=None, *, clusters=()):
        self.calls = []
        self.pipes = []
        self.answers = [
            (["k3d", "cluster", "list"], [cluster.Result(0, json.dumps(clusters))]),
            (["docker", "version"], [cluster.Result(0, "linux/amd64\n")]),
            (CTR, [cluster.Result(0, IN_CLUSTER)]),
            ([*KUBECTL, "get", "jobs"], [cluster.Result(0, SETUP_DONE)]),
            ([*KUBECTL, "get", "deployment"], [cluster.Result(0, DEPLOYMENTS)]),
            ([*KUBECTL, "get", "pods"], [cluster.Result(0, RUNNING)]),
            (READYZ, [cluster.Result(0, '{"status": "ready"}')]),
        ]
        for prefix, results in (answers or {}).items():
            self.answers.insert(0, (list(prefix), list(results)))

    def run(self, args, *, stdin=None, capture=False):
        self.calls.append({"args": list(args), "stdin": stdin, "capture": capture})
        for prefix, results in self.answers:
            if list(args[: len(prefix)]) == prefix:
                return results.pop(0) if len(results) > 1 else results[0]
        return cluster.Result(0, "")

    def pipe(self, first, second):
        self.pipes.append((list(first), list(second)))
        self.calls.append(
            {"args": ["|", *first, "|", *second], "stdin": None, "capture": False}
        )
        return self.pipe_result

    pipe_result = cluster.Result(0)

    @property
    def commands(self):
        return [call["args"] for call in self.calls]


class Clock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture
def root(tmp_path):
    shutil.copy(ROOT / ".env.example", tmp_path / ".env.example")
    shutil.copy(ROOT / "docker-compose.yml", tmp_path / "docker-compose.yml")
    spec = importlib.util.spec_from_file_location(
        "make_env", ROOT / "tools" / "dev" / "make_env.py"
    )
    make_env = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(make_env)
    assert make_env.main(["--output", str(tmp_path / ".env")]) == 0
    return tmp_path


def run(argv, shell, root, clock=None):
    clock = clock or Clock()
    return cluster.main(
        argv,
        shell=shell,
        root=root,
        which=lambda tool: f"/usr/bin/{tool}",
        sleep=clock.sleep,
        clock=clock,
    )


def settings(root):
    return dict(
        line.split("=", 1)
        for line in (root / ".env").read_text(encoding="utf-8").splitlines()
        if line[:1].isupper()
    )


def test_up_builds_creates_the_cluster_loads_the_images_and_deploys(root, capsys):
    shell = FakeShell()

    assert run(["up"], shell, root) == 0

    assert shell.commands == [
        ["docker", "compose", "--profile", "demo", "build"],
        *(["docker", "image", "inspect", image] for image in IMAGES),
        ["docker", "version", "--format", "{{.Server.Os}}/{{.Server.Arch}}"],
        ["k3d", "cluster", "list", "--output", "json"],
        [
            "k3d",
            "cluster",
            "create",
            "agentsentinel",
            "--image",
            "rancher/k3s:v1.35.5-k3s1",
            "--servers",
            "1",
            "--agents",
            "0",
            "--api-port",
            "127.0.0.1:6550",
            "--port",
            "127.0.0.1:8080:80@loadbalancer",
            "--wait",
        ],
        *(["|", *save, "|", *load] for save, load in loads()),
        CTR,
        [*KUBECTL, "apply", "-f", "k8s/base/namespace.yaml"],
        [
            *KUBECTL,
            "apply",
            "--server-side",
            "--force-conflicts",
            "--field-manager=agentsentinel-cluster",
            "-f",
            "-",
        ],
        [
            *KUBECTL,
            "delete",
            "job",
            "--selector",
            "app.kubernetes.io/component=setup",
            "--ignore-not-found",
        ],
        [*KUBECTL, "apply", "-k", "k8s/base"],
        [*KUBECTL, "rollout", "status", "statefulset/postgres", "--timeout=300s"],
        [
            *KUBECTL,
            "get",
            "jobs",
            "--selector",
            "app.kubernetes.io/component=setup",
            "--output",
            "json",
        ],
        [*KUBECTL, "get", "deployment", "--output", "name"],
        [*KUBECTL, "rollout", "status", "deployment.apps/dashboard", "--timeout=300s"],
        [*KUBECTL, "rollout", "status", "deployment.apps/gateway", "--timeout=300s"],
        [*READYZ, "python", "-c", cluster.READYZ],
    ]
    out = capsys.readouterr().out
    assert "The gateway is ready" in out
    assert "http://localhost:8080" in out


def loads(platform="linux/amd64"):
    return [
        (
            ["docker", "image", "save", "--platform", platform, image],
            [
                "docker",
                "exec",
                "--interactive",
                NODE,
                "ctr",
                "--namespace",
                "k8s.io",
                "images",
                "import",
                "--platform",
                platform,
                "-",
            ],
        )
        for image in IMAGES
    ]


def test_each_image_is_loaded_for_this_machines_platform_only(root):
    shell = FakeShell({("docker", "version"): [cluster.Result(0, "linux/arm64\n")]})

    assert run(["up"], shell, root) == 0

    assert shell.pipes == loads("linux/arm64")
    assert not any(
        command[:3] == ["k3d", "image", "import"] for command in shell.commands
    )


def test_an_image_that_did_not_reach_the_cluster_stops_the_run_before_deploying(
    root, capsys
):
    present = "\n".join(f"docker.io/{image}" for image in IMAGES[1:])
    shell = FakeShell({tuple(CTR): [cluster.Result(0, present)]})

    assert run(["up"], shell, root) == 1

    assert (
        "These images did not reach the cluster: pgvector/pgvector:0.8.7-pg17"
        in capsys.readouterr().err
    )
    assert not any(command[:1] == ["kubectl"] for command in shell.commands)


def test_a_failed_load_stops_the_run(root, capsys):
    shell = FakeShell()
    shell.pipe_result = cluster.Result(1)

    assert run(["up"], shell, root) == 1

    assert len(shell.pipes) == 1
    assert "The command above failed." in capsys.readouterr().err


def test_an_unexpected_platform_from_docker_stops_the_run(root, capsys):
    shell = FakeShell({("docker", "version"): [cluster.Result(0, "linux/amd64 extra")]})

    assert run(["up"], shell, root) == 1

    assert "unexpected platform" in capsys.readouterr().err


def test_a_failed_wait_lists_the_pods_so_the_stuck_one_can_be_seen(root, capsys):
    postgres = (*KUBECTL, "rollout", "status", "statefulset/postgres")
    shell = FakeShell({postgres: [cluster.Result(1)]})

    assert run(["up"], shell, root) == 1

    assert shell.commands[-1] == [*KUBECTL, "get", "pods"]
    assert "kubectl describe pod -n agentsentinel" in capsys.readouterr().err


def test_up_reports_what_the_gateway_lacks_until_it_is_ready(root, capsys):
    waiting = '{"status": "not_ready", "audit": "unavailable"}'
    shell = FakeShell(
        {
            tuple(READYZ): [
                cluster.Result(1, waiting),
                cluster.Result(1, waiting),
                cluster.Result(0, '{"status": "ready"}'),
            ]
        }
    )
    clock = Clock()

    assert run(["up"], shell, root, clock) == 0

    out = capsys.readouterr().out
    assert out.count(f"Not ready yet: {waiting}") == 1
    assert clock.sleeps == [5, 5]


def test_up_fails_when_the_gateway_is_never_ready(root, capsys):
    shell = FakeShell({tuple(READYZ): [cluster.Result(1, "")]})
    clock = Clock()

    assert run(["up"], shell, root, clock) == 1

    assert "Not ready yet: no answer" in capsys.readouterr().out
    assert shell.commands[-1] == [*KUBECTL, "get", "pods"]
    assert clock.now == 180


def test_up_reuses_an_existing_cluster_and_restarts_the_services_on_the_new_images(
    root, capsys
):
    shell = FakeShell(clusters=[{"name": "agentsentinel"}])

    assert run(["up"], shell, root) == 0

    assert not any(
        command[:3] == ["k3d", "cluster", "create"] for command in shell.commands
    )
    restart = shell.commands.index([*KUBECTL, "rollout", "restart", "deployment"])
    assert shell.commands[restart - 1] == [*KUBECTL, "apply", "-k", "k8s/base"]
    assert "Reusing" in capsys.readouterr().out


def test_another_cluster_is_not_mistaken_for_this_one(root):
    shell = FakeShell(clusters=[{"name": "something-else"}])

    assert run(["up"], shell, root) == 0

    assert any(
        command[:3] == ["k3d", "cluster", "create"] for command in shell.commands
    )


def test_the_secret_holds_every_setting_from_env_and_reaches_kubectl_only_on_stdin(
    root,
):
    shell = FakeShell()

    assert run(["up"], shell, root) == 0

    (secret_call,) = [call for call in shell.calls if call["stdin"] is not None]
    secret = json.loads(secret_call["stdin"])
    expected = settings(root)
    assert secret["metadata"] == {
        "name": "agentsentinel",
        "namespace": "agentsentinel",
        "labels": {"app.kubernetes.io/part-of": "agentsentinel"},
    }
    assert secret["type"] == "Opaque"
    assert {
        name: base64.b64decode(value).decode("utf-8")
        for name, value in secret["data"].items()
    } == expected
    secrets = {value for value in expected.values() if value}
    for call in shell.calls:
        assert not secrets & set(call["args"])
        assert not any(value in " ".join(call["args"]) for value in secrets)


def test_up_without_building_uses_the_images_already_built(root):
    shell = FakeShell()

    assert run(["up", "--no-build"], shell, root) == 0

    assert ["docker", "compose", "--profile", "demo", "build"] not in shell.commands


def test_up_without_building_stops_when_an_image_is_missing(root, capsys):
    gateway = "agentsentinel/sentinel-gateway:local"
    shell = FakeShell({("docker", "image", "inspect", gateway): [cluster.Result(1)]})

    assert run(["up", "--no-build"], shell, root) == 1

    assert f"{gateway} is missing" in capsys.readouterr().err
    assert not any(command[0] == "k3d" for command in shell.commands)


def test_up_pulls_the_database_image_when_docker_does_not_have_it(root):
    database = "pgvector/pgvector:0.8.7-pg17"
    shell = FakeShell({("docker", "image", "inspect", database): [cluster.Result(1)]})

    assert run(["up"], shell, root) == 0

    assert ["docker", "pull", database] in shell.commands


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ("delete", "There is no .env. Run: py tools/dev/make_env.py"),
        ("drop", ".env lacks GROQ_API_KEY. Run: py tools/dev/make_env.py --update"),
        ("placeholder", ".env still has replace-me for STAFF_TOKEN_KEY."),
    ],
)
def test_up_stops_before_doing_anything_when_env_is_not_ready(
    root, capsys, change, message
):
    env = root / ".env"
    lines = env.read_text(encoding="utf-8").splitlines()
    if change == "delete":
        env.unlink()
    elif change == "drop":
        env.write_text(
            "\n".join(line for line in lines if not line.startswith("GROQ_API_KEY=")),
            encoding="utf-8",
        )
    else:
        env.write_text(
            "\n".join(
                "STAFF_TOKEN_KEY=replace-me"
                if line.startswith("STAFF_TOKEN_KEY=")
                else line
                for line in lines
            ),
            encoding="utf-8",
        )
    shell = FakeShell()

    assert run(["up"], shell, root) == 2

    assert message in capsys.readouterr().err
    assert shell.calls == []


def test_a_missing_tool_is_named_before_anything_runs(root, capsys):
    shell = FakeShell()

    code = cluster.main(
        ["up"],
        shell=shell,
        root=root,
        which=lambda tool: None if tool in {"k3d", "kubectl"} else tool,
    )

    assert code == 2
    assert "k3d and kubectl not found" in capsys.readouterr().err
    assert shell.calls == []


def test_a_failed_command_stops_the_run_with_its_exit_code(root, capsys):
    shell = FakeShell({("k3d", "cluster", "create"): [cluster.Result(3)]})

    assert run(["up"], shell, root) == 3

    assert "The command above failed." in capsys.readouterr().err
    assert not any(
        command[:3] == ["k3d", "image", "import"] for command in shell.commands
    )


def test_up_waits_for_the_setup_jobs_to_finish(root):
    running = jobs(job("audit-setup"), job("rag-setup", "Complete"))
    shell = FakeShell(
        {
            (*KUBECTL, "get", "jobs"): [
                cluster.Result(0, running),
                cluster.Result(0, running),
                cluster.Result(0, SETUP_DONE),
            ]
        }
    )
    clock = Clock()

    assert run(["up"], shell, root, clock) == 0

    assert clock.sleeps == [5, 5]


def test_a_failed_setup_job_shows_its_logs_and_stops(root, capsys):
    failed = jobs(job("audit-setup", "Complete"), job("rag-setup", "Failed"))
    shell = FakeShell({(*KUBECTL, "get", "jobs"): [cluster.Result(0, failed)]})

    assert run(["up"], shell, root) == 1

    assert [*KUBECTL, "logs", "job/rag-setup", "--all-containers"] in shell.commands
    assert "Setup failed: rag-setup." in capsys.readouterr().err
    assert not any(
        "rollout" in command and "deployment.apps/gateway" in command
        for command in shell.commands
    )


def test_setup_jobs_that_never_finish_are_named_when_the_wait_ends(root, capsys):
    running = jobs(job("audit-setup", "Complete"), job("rag-setup"))
    shell = FakeShell({(*KUBECTL, "get", "jobs"): [cluster.Result(0, running)]})
    clock = Clock()

    assert run(["up"], shell, root, clock) == 1

    assert "Still waiting after 900 seconds for: rag-setup" in capsys.readouterr().err
    assert clock.now == 900
    assert shell.commands[-1] == [*KUBECTL, "get", "pods"]


def test_scenarios_run_vera_afresh_show_her_results_and_pass(root, capsys):
    shell = FakeShell(
        {
            (*KUBECTL, "get", "jobs"): [
                cluster.Result(0, jobs(job("vera", "Complete")))
            ],
        },
        clusters=[{"name": "agentsentinel"}],
    )

    assert run(["scenarios"], shell, root) == 0

    assert shell.commands == [
        ["k3d", "cluster", "list", "--output", "json"],
        [*READYZ, "python", "-c", cluster.READYZ],
        [*KUBECTL, "delete", "job", "vera", "--ignore-not-found"],
        [*KUBECTL, "apply", "-k", "k8s/scenarios"],
        [*KUBECTL, "get", "pods", "--selector", VERA_POD, "--output", "json"],
        [*KUBECTL, "logs", "job/vera", "--container", "vera", "--follow"],
        [
            *KUBECTL,
            "get",
            "jobs",
            "--selector",
            "app.kubernetes.io/name=vera",
            "--output",
            "json",
        ],
    ]
    assert "Every active scenario passed." in capsys.readouterr().out


def test_scenarios_do_not_start_while_the_gateway_is_not_ready(root, capsys):
    shell = FakeShell(
        {
            tuple(READYZ): [
                cluster.Result(1, '{"status": "not_ready", "policy": "unavailable"}')
            ]
        },
        clusters=[{"name": "agentsentinel"}],
    )

    assert run(["scenarios"], shell, root) == 1

    assert "The gateway was not ready after 180 seconds." in capsys.readouterr().err
    assert [*KUBECTL, "apply", "-k", "k8s/scenarios"] not in shell.commands


def test_scenarios_wait_for_veras_pod_before_showing_her_results(root):
    pending = json.dumps({"items": [{"status": {"phase": "Pending"}}]})
    shell = FakeShell(
        {
            (*KUBECTL, "get", "pods"): [
                cluster.Result(0, pending),
                cluster.Result(0, RUNNING),
            ],
            (*KUBECTL, "get", "jobs"): [
                cluster.Result(0, jobs(job("vera", "Complete")))
            ],
        },
        clusters=[{"name": "agentsentinel"}],
    )
    clock = Clock()

    assert run(["scenarios"], shell, root, clock) == 0

    pods = shell.commands.index(
        [*KUBECTL, "get", "pods", "--selector", VERA_POD, "--output", "json"]
    )
    assert shell.commands[pods + 1] == shell.commands[pods]
    assert shell.commands[pods + 2][5] == "logs"


def test_a_pod_that_never_starts_is_reported(root, capsys):
    pending = json.dumps({"items": [{"status": {"phase": "Pending"}}]})
    shell = FakeShell(
        {(*KUBECTL, "get", "pods", "--selector"): [cluster.Result(0, pending)]},
        clusters=[{"name": "agentsentinel"}],
    )
    clock = Clock()

    assert run(["scenarios"], shell, root, clock) == 1

    assert "The pod did not start within 120 seconds." in capsys.readouterr().err
    assert shell.commands[-1] == [*KUBECTL, "get", "pods"]


def test_failed_scenarios_fail_the_command(root, capsys):
    shell = FakeShell(
        {(*KUBECTL, "get", "jobs"): [cluster.Result(0, jobs(job("vera", "Failed")))]},
        clusters=[{"name": "agentsentinel"}],
    )

    assert run(["scenarios"], shell, root) == 1

    assert "Vera's scenarios failed." in capsys.readouterr().err


def test_scenarios_need_the_cluster(root, capsys):
    shell = FakeShell()

    assert run(["scenarios"], shell, root) == 2

    assert "Run: py k8s/cluster.py up" in capsys.readouterr().err
    assert shell.commands == [["k3d", "cluster", "list", "--output", "json"]]


def test_down_deletes_only_this_cluster(root):
    shell = FakeShell(clusters=[{"name": "agentsentinel"}, {"name": "other"}])

    assert run(["down"], shell, root) == 0

    assert shell.commands[-1] == ["k3d", "cluster", "delete", "agentsentinel"]


def test_down_without_a_cluster_changes_nothing(root, capsys):
    shell = FakeShell()

    assert run(["down"], shell, root) == 0

    assert shell.commands == [["k3d", "cluster", "list", "--output", "json"]]
    assert "There is no cluster agentsentinel." in capsys.readouterr().out


def test_every_kubectl_command_names_this_cluster_and_namespace(root):
    vera_done = jobs(job("vera", "Complete"))
    shell = FakeShell(
        {
            (*KUBECTL, "get", "jobs"): [
                cluster.Result(0, SETUP_DONE),
                cluster.Result(0, vera_done),
            ]
        },
        clusters=[{"name": "agentsentinel"}],
    )

    assert run(["up"], shell, root) == 0
    assert run(["scenarios"], shell, root) == 0

    kubectl = [command for command in shell.commands if command[0] == "kubectl"]
    assert kubectl
    assert all(command[:5] == KUBECTL for command in kubectl)


def test_the_images_are_the_ones_docker_compose_runs():
    assert cluster.compose_images(ROOT) == IMAGES


def pod(name, ready=True, deleting=False):
    metadata = {"name": name}
    if deleting:
        metadata["deletionTimestamp"] = "2026-12-18T21:00:00Z"
    return {
        "metadata": metadata,
        "status": {"conditions": [{"type": "Ready", "status": str(ready)}]},
    }


def pods(*items):
    return cluster.Result(0, json.dumps({"items": list(items)}))


def replicas(count):
    return cluster.Result(0, json.dumps({"spec": {"replicas": count}}))


def selector(name):
    return (*KUBECTL, "get", "pods", "--selector", f"app.kubernetes.io/name={name}")


def healing(risk=None, gateway=None, readyz=None):
    """A cluster where a deleted pod of each Deployment is replaced on the next look."""
    answers = {
        (*KUBECTL, "get", "deployment", "risk-engine"): [replicas(2)],
        (*KUBECTL, "get", "deployment", "gateway"): [replicas(1)],
        selector("risk-engine"): risk
        or [
            pods(pod("risk-engine-a"), pod("risk-engine-b")),
            pods(
                pod("risk-engine-a", deleting=True),
                pod("risk-engine-b"),
                pod("risk-engine-c", ready=False),
            ),
            pods(pod("risk-engine-b"), pod("risk-engine-c")),
        ],
        selector("gateway"): gateway
        or [
            pods(pod("gateway-a")),
            pods(pod("gateway-a", deleting=True)),
            pods(pod("gateway-b")),
        ],
    }
    answers[tuple(READYZ)] = readyz or [
        cluster.Result(0, '{"status": "ready", "risk": "ready"}')
    ]
    return FakeShell(answers, clusters=[{"name": "agentsentinel"}])


def test_heal_deletes_a_risk_engine_pod_then_the_gateways_and_sees_both_replaced(
    root, capsys
):
    shell = healing()
    clock = Clock()

    assert run(["heal"], shell, root, clock) == 0

    deletes = [command for command in shell.commands if "delete" in command]
    assert deletes == [
        [*KUBECTL, "delete", "pod", "risk-engine-a", "--wait=false"],
        [*KUBECTL, "delete", "pod", "gateway-a", "--wait=false"],
    ]
    out = capsys.readouterr().out
    assert (
        "risk-engine is back to 2 ready pods after 2 seconds, with the new pod risk-engine-c"
        in out
    )
    assert (
        "gateway is back to 1 ready pod after 2 seconds, with the new pod gateway-b"
        in out
    )
    assert "The gateway reached the risk engine in 2 of 2 checks" in out
    assert "AT-14 passed" in out
    assert shell.commands[-1] == [*KUBECTL, "get", "pods"]


def test_heal_reports_when_the_gateway_lost_the_risk_engine_for_a_moment(root, capsys):
    replacing = pods(
        pod("risk-engine-a", deleting=True),
        pod("risk-engine-b"),
        pod("risk-engine-c", ready=False),
    )
    shell = healing(
        risk=[
            pods(pod("risk-engine-a"), pod("risk-engine-b")),
            replacing,
            replacing,
            pods(pod("risk-engine-b"), pod("risk-engine-c")),
        ],
        readyz=[
            cluster.Result(0, '{"status": "ready", "risk": "ready"}'),
            cluster.Result(0, '{"status": "ready", "risk": "ready"}'),
            cluster.Result(0, '{"status": "ready", "risk": "unavailable"}'),
            cluster.Result(0, '{"status": "ready", "risk": "ready"}'),
        ],
    )
    clock = Clock()

    assert run(["heal"], shell, root, clock) == 0

    out = capsys.readouterr().out
    assert "reached the risk engine in 2 of 3 checks" in out
    assert "risk-engine is back to 2 ready pods after 4 seconds" in out


def test_heal_fails_when_a_pod_is_not_replaced_in_time(root, capsys):
    stuck = [
        pods(pod("gateway-a")),
        pods(pod("gateway-a", deleting=True), pod("gateway-b", ready=False)),
    ]
    shell = healing(gateway=stuck)
    clock = Clock()

    assert run(["heal"], shell, root, clock) == 1

    assert "gateway was not restored within 180 seconds." in capsys.readouterr().err
    assert shell.commands[-1] == [*KUBECTL, "get", "pods"]


def test_heal_does_not_start_when_pods_are_already_missing(root, capsys):
    shell = healing(risk=[pods(pod("risk-engine-a"))])

    assert run(["heal"], shell, root) == 1

    assert "risk-engine has 1 of 2 pods ready" in capsys.readouterr().err
    assert not any("delete" in command for command in shell.commands)


def test_heal_needs_the_cluster(root, capsys):
    assert run(["heal"], FakeShell(), root) == 2

    assert "Run: py k8s/cluster.py up" in capsys.readouterr().err


BANK_CONTROL = (*READYZ, "python", "-c", cluster.BANK_FROM_GATEWAY)
BYPASS_LOGS = (*KUBECTL, "logs", "job/bypass-check")
REFUSED = {
    "outcome": "blocked",
    "address": "10.43.12.7",
    "detail": "ConnectionRefusedError: [Errno 111] Connection refused",
}
REACHED = {"outcome": "reached", "address": "10.43.0.20", "detail": ""}


def checking(bank=REFUSED, gateway=REACHED, control=0, logs=None):
    found = json.dumps({"bank": bank, "gateway": gateway})
    return FakeShell(
        {
            BANK_CONTROL: [cluster.Result(control, "")],
            (*KUBECTL, "get", "jobs"): [
                cluster.Result(0, jobs(job("bypass-check", "Complete")))
            ],
            BYPASS_LOGS: [cluster.Result(0, found if logs is None else logs)],
        },
        clusters=[{"name": "agentsentinel"}],
    )


def test_bypass_passes_when_the_bank_refuses_the_agent_and_the_gateway_answers(
    root, capsys
):
    shell = checking()

    assert run(["bypass"], shell, root) == 0

    assert shell.commands == [
        ["k3d", "cluster", "list", "--output", "json"],
        [*READYZ, "python", "-c", cluster.READYZ],
        list(BANK_CONTROL),
        [*KUBECTL, "delete", "job", "bypass-check", "--ignore-not-found"],
        [*KUBECTL, "apply", "-k", "k8s/bypass"],
        [
            *KUBECTL,
            "get",
            "jobs",
            "--selector",
            "app.kubernetes.io/name=bypass-check",
            "--output",
            "json",
        ],
        [*KUBECTL, "logs", "job/bypass-check", "--container", "bypass-check"],
    ]
    out = capsys.readouterr().out
    assert "From the gateway's pod, the bank answers" in out
    assert (
        "From an agent pod, the bank directly: blocked (ConnectionRefusedError: "
        "[Errno 111] Connection refused), though its name resolved to 10.43.12.7"
    ) in out
    assert "From an agent pod, the gateway: reached" in out
    assert "Bypass test passed" in out


def test_bypass_fails_when_the_agent_reaches_the_bank(root, capsys):
    assert run(["bypass"], checking(bank=REACHED), root) == 1

    assert "not cut off from the bank" in capsys.readouterr().err


def test_bypass_fails_when_the_bank_has_no_address_instead_of_refusing(root, capsys):
    missing = {"outcome": "no address", "address": None, "detail": "Name not known"}

    assert run(["bypass"], checking(bank=missing), root) == 1

    assert (
        "no address. The NetworkPolicy is not doing its job." in capsys.readouterr().err
    )


def test_bypass_fails_when_the_agent_cannot_reach_the_gateway_either(root, capsys):
    assert run(["bypass"], checking(gateway=REFUSED), root) == 1

    assert "cannot reach the gateway either" in capsys.readouterr().err


def test_bypass_needs_the_bank_to_answer_the_gateway_first(root, capsys):
    shell = checking(control=1)

    assert run(["bypass"], shell, root) == 1

    assert "would prove nothing" in capsys.readouterr().err
    assert [*KUBECTL, "apply", "-k", "k8s/bypass"] not in shell.commands


def test_bypass_reports_a_check_that_gave_no_result(root, capsys):
    assert (
        run(["bypass"], checking(logs="Traceback (most recent call last):"), root) == 1
    )

    assert "The bypass check (complete) gave no result." in capsys.readouterr().err


def test_bypass_needs_the_cluster(root, capsys):
    assert run(["bypass"], FakeShell(), root) == 2

    assert "Run: py k8s/cluster.py up" in capsys.readouterr().err


HPA = (*KUBECTL, "get", "horizontalpodautoscalers.v2.autoscaling", "gateway")
LOAD_LOGS = (*KUBECTL, "logs", "job/gateway-load")
LOADED = {
    "correlation_id": "3bc69e66-7508-412c-b062-11daab463b23",
    "decision": "ALLOW",
    "seconds": 180,
    "answers": {"answered from the record": 41250},
}


def sees(cpu, wanted):
    """What the autoscaler answers: the copies' CPU, and the copies it wants."""
    current = [] if cpu is None else [{"averageUtilization": cpu}]
    return cluster.Result(
        0,
        json.dumps(
            {
                "spec": {
                    "minReplicas": 2,
                    "maxReplicas": 5,
                    "metrics": [
                        {
                            "type": "Resource",
                            "resource": {
                                "name": "cpu",
                                "target": {
                                    "type": "Utilization",
                                    "averageUtilization": 70,
                                },
                            },
                        }
                    ],
                },
                "status": {
                    "desiredReplicas": wanted,
                    "currentMetrics": [
                        {"type": "Resource", "resource": {"name": "cpu", "current": c}}
                        for c in current
                    ],
                },
            }
        ),
    )


def gateways(count, starting=0):
    return pods(
        *(pod(f"gateway-{n}") for n in range(count)),
        *(pod(f"gateway-new-{n}", ready=False) for n in range(starting)),
    )


def scaling(
    autoscaler=None, copies=None, load=("", "", "", "Complete"), logs=LOADED, **kwargs
):
    """A cluster whose gateway goes from two copies to five under load, and back."""
    return FakeShell(
        {
            HPA: autoscaler
            or [
                sees(3, 2),
                sees(3, 2),
                sees(312, 5),
                sees(312, 5),
                sees(118, 5),
                sees(4, 5),
                sees(3, 2),
            ],
            selector("gateway"): copies
            or [
                gateways(2),
                gateways(2),
                gateways(2, starting=3),
                gateways(5),
                gateways(5),
                gateways(5),
                gateways(2),
            ],
            (*KUBECTL, "get", "jobs"): [
                cluster.Result(0, jobs(job("gateway-load", state or None)))
                for state in load
            ],
            LOAD_LOGS: [
                cluster.Result(0, logs if isinstance(logs, str) else json.dumps(logs))
            ],
        },
        clusters=[{"name": "agentsentinel"}],
        **kwargs,
    )


def test_scale_passes_when_the_autoscaler_adds_copies_under_load_and_removes_them(
    root, capsys
):
    shell = scaling()

    assert run(["scale"], shell, root) == 0

    changes = [
        command
        for command in shell.commands
        if {"apply", "delete"} & set(command) and command[0] == "kubectl"
    ]
    assert changes == [
        [*KUBECTL, "delete", "job", "gateway-load", "--ignore-not-found"],
        [*KUBECTL, "apply", "-k", "k8s/load"],
    ]
    assert all(c[:5] == KUBECTL for c in shell.commands if c[0] == "kubectl")
    out = capsys.readouterr().out
    assert "Before the load: 2 copies, CPU at 3% of their request" in out
    assert "0 s: CPU 3% of the request, the autoscaler wants 2 copies, 2 ready" in out
    assert "5 s: CPU 312% of the request, the autoscaler wants 5 copies, 2 ready" in out
    assert (
        "10 s: CPU 312% of the request, the autoscaler wants 5 copies, 5 ready" in out
    )
    assert "decided the load's request once (ALLOW) and answered 41250 copies" in out
    assert "Back to 2 copies 5 seconds after the load" in out
    assert (
        "Scaling test passed: under load CPU reached 312% of the request, the "
        "autoscaler took the gateway from 2 to 5 copies, and back to 2 afterwards."
    ) in out


def test_scale_shows_the_same_figures_only_once(root, capsys):
    shell = scaling(
        autoscaler=[sees(3, 2), sees(200, 5), sees(200, 5), sees(200, 5), sees(3, 2)],
        copies=[gateways(2), gateways(5), gateways(5), gateways(5), gateways(2)],
        load=("", "", "Complete"),
    )

    assert run(["scale"], shell, root) == 0

    assert capsys.readouterr().out.count("CPU 200% of the request") == 1


def test_scale_waits_for_figures_and_for_the_fewest_copies_before_the_load(root):
    shell = scaling(
        autoscaler=[
            sees(None, 2),
            sees(90, 3),
            sees(3, 2),
            sees(3, 2),
            sees(250, 5),
            sees(3, 2),
        ],
        copies=[
            gateways(2),
            gateways(3),
            gateways(3),
            gateways(2),
            gateways(5),
            gateways(2),
        ],
        load=("Complete",),
    )
    # The third look finds two copies wanted but three still ready, so it waits once more.
    clock = Clock()

    assert run(["scale"], shell, root, clock) == 0

    load = shell.commands.index([*KUBECTL, "apply", "-k", "k8s/load"])
    looks = [c for c in shell.commands[:load] if tuple(c[: len(HPA)]) == HPA]
    assert len(looks) == 4


def test_scale_says_so_when_metrics_server_gives_no_figures(root, capsys):
    shell = scaling(autoscaler=[sees(None, 2)], copies=[gateways(2)])
    clock = Clock()

    assert run(["scale"], shell, root, clock) == 1

    error = capsys.readouterr().err
    assert "After 600 seconds the autoscaler has no CPU figure" in error
    assert "get pods -n kube-system" in error
    assert [*KUBECTL, "apply", "-k", "k8s/load"] not in shell.commands


def test_scale_fails_when_the_load_adds_no_copies(root, capsys):
    shell = scaling(autoscaler=[sees(41, 2)], copies=[gateways(2)])

    assert run(["scale"], shell, root) == 1

    assert (
        "The autoscaler added no copies. CPU reached 41% of the request, and it adds "
        "copies above 70%."
    ) in capsys.readouterr().err


def test_scale_fails_when_the_added_copies_are_never_removed(root, capsys):
    shell = scaling(
        autoscaler=[sees(3, 2), sees(3, 2), sees(300, 5)],
        copies=[gateways(2), gateways(2), gateways(5)],
    )

    assert run(["scale"], shell, root) == 1

    assert (
        "the gateway has 5 copies ready and the autoscaler wants 5, not 2. CPU is at 300%"
    ) in capsys.readouterr().err


def test_scale_fails_when_a_replica_decides_the_same_request_again(root, capsys):
    twice = {
        **LOADED,
        "answers": {"answered from the record": 9000, "decided again": 2},
    }

    assert run(["scale"], scaling(logs=twice), root) == 1

    assert (
        "2 copies of one request were decided again. The replicas are not sharing"
        in capsys.readouterr().err
    )


def test_scale_fails_when_the_gateway_answers_nothing(root, capsys):
    refused = {**LOADED, "answers": {"HTTP 401": 700}}

    assert run(["scale"], scaling(logs=refused), root) == 1

    assert "answered none of the load's requests: {'HTTP 401': 700}" in (
        capsys.readouterr().err
    )


def test_scale_shows_the_other_answers_the_load_got(root, capsys):
    mixed = {
        **LOADED,
        "answers": {"answered from the record": 9000, "no answer": 3, "HTTP 503": 1},
    }

    assert run(["scale"], scaling(logs=mixed), root) == 0

    assert "Other answers: 1 HTTP 503, 3 no answer" in capsys.readouterr().out


def test_scale_reports_a_load_that_gave_no_result(root, capsys):
    broken = scaling(logs="Traceback (most recent call last):", load=("Failed",))

    assert run(["scale"], broken, root) == 1

    assert "kubectl logs -n agentsentinel job/gateway-load" in capsys.readouterr().err


def test_scale_fails_when_the_load_never_ends(root, capsys):
    shell = scaling(load=("",))
    clock = Clock()

    assert run(["scale"], shell, root, clock) == 1

    assert "The load did not end within 360 seconds." in capsys.readouterr().err


def test_scale_needs_the_cluster(root, capsys):
    assert run(["scale"], FakeShell(), root) == 2

    assert "Run: py k8s/cluster.py up" in capsys.readouterr().err


OLD = "agentsentinel/risk-engine:local"
NEW = "agentsentinel/risk-engine:next"
WRONG = "agentsentinel/opa:local"
UNDO = [*KUBECTL, "rollout", "undo", "deployment/risk-engine"]


def releases(image):
    return [
        *KUBECTL,
        "set",
        "image",
        "deployment/risk-engine",
        f"risk-engine={image}",
    ]


def engine(name, image=OLD, ready=True, running=True, deleting=False):
    found = pod(f"risk-engine-{name}", ready=ready, deleting=deleting)
    found["spec"] = {"containers": [{"image": image}]}
    found["status"]["containerStatuses"] = [
        {"state": {"running": {}} if running else {"waiting": {}}}
    ]
    return found


BOTH_OLD = pods(engine("a"), engine("b"))
FIRST_NEW = pods(engine("a"), engine("b"), engine("c", NEW, ready=False))
SECOND_NEW = pods(
    engine("a", deleting=True), engine("b"), engine("c", NEW), engine("d", NEW, False)
)
BOTH_NEW = pods(engine("b", deleting=True), engine("c", NEW), engine("d", NEW))
GOING_BACK = pods(engine("c", NEW), engine("d", NEW), engine("e", ready=False))
BACK = pods(engine("e"), engine("f"))
WRONG_STARTS = pods(engine("e"), engine("f"), engine("g", WRONG, False, running=False))
WRONG_RUNS = pods(engine("e"), engine("f"), engine("g", WRONG, ready=False))
WRONG_GONE = pods(
    engine("e"), engine("f"), engine("g", WRONG, ready=False, deleting=True)
)
REACHES = cluster.Result(0, '{"status": "ready", "risk": "ready"}')
MISSES = cluster.Result(0, '{"status": "ready", "risk": "unavailable"}')
WRONG_LOOKS = cluster.WRONG_SECONDS // cluster.HEAL_POLL_SECONDS + 2


def rolling(engines=None, readyz=None, **answers):
    """A cluster where the new image replaces both copies, the old one comes back, and
    the wrong image never becomes ready."""
    return FakeShell(
        {
            # Only the checks' own look at the pods, not the listing shown to people.
            (*selector("risk-engine"), "--output", "json"): engines
            or [
                BOTH_OLD,
                BOTH_OLD,
                FIRST_NEW,
                SECOND_NEW,
                BOTH_NEW,
                BOTH_NEW,
                GOING_BACK,
                BACK,
                BACK,
                WRONG_STARTS,
                *[WRONG_RUNS] * WRONG_LOOKS,
                WRONG_GONE,
            ],
            (*KUBECTL, "get", "deployment", "risk-engine"): [replicas(2)],
            tuple(CTR): [cluster.Result(0, f"docker.io/{NEW}")],
            tuple(READYZ): readyz or [REACHES],
        },
        clusters=[{"name": "agentsentinel"}],
    )


def test_rollout_releases_a_new_image_rolls_it_back_and_survives_a_wrong_one(
    root, capsys
):
    shell = rolling()

    assert run(["rollout"], shell, root, Clock()) == 0

    changes = [
        command
        for command in shell.commands
        if command[0] == "kubectl" and {"set", "undo"} & set(command)
    ]
    assert changes == [releases(NEW), UNDO, releases(WRONG), UNDO]
    assert all(c[:5] == KUBECTL for c in shell.commands if c[0] == "kubectl")
    out = capsys.readouterr().out
    assert f"0 s: {OLD} 2 of 2 ready" in out
    assert f"2 s: {OLD} 2 of 2 ready, {NEW} 0 of 1 ready" in out
    assert f"4 s: {OLD} 1 of 1 ready, {NEW} 1 of 2 ready" in out
    assert f"6 s: {NEW} 2 of 2 ready" in out
    assert "The new image runs in every copy after 6 seconds, all ready" in out
    assert "The old image is back in every copy after 4 seconds" in out
    assert f"{WRONG} 0 of 1 ready, {OLD} 2 of 2 ready" in out
    assert "never passed its health checks, so the 2 old copies stayed" in out
    assert "Only the old image runs again after 0 seconds" in out
    checks = shell.commands.count([*READYZ, "python", "-c", cluster.READYZ]) - 1
    assert f"reached the risk engine in {checks} of {checks} checks" in out
    assert "AT-15 passed" in out


def test_rollout_builds_and_loads_a_new_image_before_it_changes_anything(root):
    shell = rolling()

    assert run(["rollout"], shell, root, Clock()) == 0

    build = [
        "docker",
        "build",
        "--file",
        "services/risk-engine/Dockerfile",
        "--label",
        "org.opencontainers.image.version=next",
        "--provenance=false",
        "--tag",
        NEW,
        ".",
    ]
    (loaded,) = shell.pipes
    assert loaded[0][-1] == NEW
    built = shell.commands.index(build)
    piped = shell.commands.index(["|", *loaded[0], "|", *loaded[1]])
    assert built < piped < shell.commands.index(releases(NEW))


def test_rollout_does_not_start_unless_only_the_old_image_runs(root, capsys):
    for engines in (
        pods(engine("a")),
        pods(engine("a"), engine("b", ready=False)),
        pods(engine("c", NEW), engine("d", NEW)),
    ):
        shell = rolling(engines=[engines])

        assert run(["rollout"], shell, root, Clock()) == 1

        assert (
            f"does not have 2 ready copies of {OLD}, so the test cannot start. Run: "
            "py k8s/cluster.py up"
        ) in capsys.readouterr().err
        assert not any("set" in command for command in shell.commands)


def test_rollout_puts_the_old_image_back_when_the_new_one_never_becomes_ready(
    root, capsys
):
    shell = rolling(engines=[BOTH_OLD, BOTH_OLD, FIRST_NEW])

    assert run(["rollout"], shell, root, Clock()) == 1

    printed = capsys.readouterr()
    assert f"{NEW} was not in every copy, ready, within 300 seconds." in printed.err
    assert f"Putting the risk engine back on {OLD}" in printed.out
    assert shell.commands[-1] == releases(OLD)
    assert "AT-15 passed" not in printed.out


def test_the_first_error_is_reported_even_if_the_old_image_cannot_be_put_back(
    root, capsys
):
    shell = rolling(engines=[BOTH_OLD, BOTH_OLD, FIRST_NEW])
    shell.answers.insert(0, (releases(OLD), [cluster.Result(1)]))

    assert run(["rollout"], shell, root, Clock()) == 1

    assert "was not in every copy" in capsys.readouterr().err


def test_rollout_reports_one_missed_check_and_goes_on(root, capsys):
    shell = rolling(readyz=[REACHES, REACHES, MISSES, REACHES])

    assert run(["rollout"], shell, root, Clock()) == 0

    checks = shell.commands.count([*READYZ, "python", "-c", cluster.READYZ]) - 1
    out = capsys.readouterr().out
    assert f"reached the risk engine in {checks - 1} of {checks} checks" in out


def test_rollout_fails_when_the_risk_engine_stops_answering(root, capsys):
    shell = rolling(readyz=[REACHES, REACHES, MISSES])

    assert run(["rollout"], shell, root, Clock()) == 1

    assert "could not reach the risk engine twice in a row" in capsys.readouterr().err
    assert shell.commands[-1] == releases(OLD)


def rolled_back_then(*engines):
    return [BOTH_OLD, BOTH_NEW, BACK, *engines]


def test_rollout_fails_when_the_wrong_image_passes_the_health_checks(root, capsys):
    ready = pods(engine("e"), engine("f"), engine("g", WRONG))
    shell = rolling(engines=rolled_back_then(ready))

    assert run(["rollout"], shell, root, Clock()) == 1

    assert f"{WRONG} passed the risk engine's health checks." in capsys.readouterr().err


def test_rollout_fails_when_the_wrong_image_costs_a_copy(root, capsys):
    fewer = pods(engine("e"), engine("g", WRONG, ready=False))
    shell = rolling(engines=rolled_back_then(fewer))

    assert run(["rollout"], shell, root, Clock()) == 1

    assert "Fewer than 2 copies were ready" in capsys.readouterr().err


def test_rollout_fails_when_the_wrong_image_never_starts(root, capsys):
    shell = rolling(engines=rolled_back_then(WRONG_STARTS))

    assert run(["rollout"], shell, root, Clock()) == 1

    assert "did not start within 300 seconds" in capsys.readouterr().err


def test_a_failed_build_changes_nothing_in_the_cluster(root):
    shell = rolling()
    shell.answers.insert(0, (["docker", "build"], [cluster.Result(1)]))

    assert run(["rollout"], shell, root, Clock()) == 1

    assert not any("set" in command for command in shell.commands)


def test_rollout_needs_the_cluster(root, capsys):
    assert run(["rollout"], FakeShell(), root) == 2

    assert "Run: py k8s/cluster.py up" in capsys.readouterr().err
