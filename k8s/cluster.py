"""Run AgentSentinel on a local k3d cluster: the Kubernetes profile (US-23a, ADR-026).

From the repository root, with Docker Desktop running and k3d and kubectl installed:

    py k8s/cluster.py up            build the images, create the cluster, deploy, wait
    py k8s/cluster.py scenarios     run Vera's scenarios in the cluster
    py k8s/cluster.py heal          AT-14: delete pods and watch Kubernetes replace them
    py k8s/cluster.py bypass        check the agent cannot reach the bank directly
    py k8s/cluster.py scale         load the gateway and watch the autoscaler add copies
    py k8s/cluster.py rollout       AT-15: release a risk engine image and roll it back
    py k8s/cluster.py down          delete the cluster, its database included

"up" builds the images with Docker Compose, so both profiles run the same images
(ADR-006). It creates the cluster the first time and reuses it after that: the setup
jobs run again and every service restarts on the images just built. The Secret comes
from .env (py tools/dev/make_env.py); it reaches kubectl on standard input and is
never written to a file. After a change to .env, delete the cluster and start again,
because the database keeps the passwords it was first given (as with
docker compose down -v).

Staff sign in to the dashboard on http://localhost:8080.
"""

import argparse
import base64
import json
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

CLUSTER = "agentsentinel"
CONTEXT = f"k3d-{CLUSTER}"
NAMESPACE = "agentsentinel"
SECRET = "agentsentinel"
K3S_IMAGE = "rancher/k3s:v1.35.5-k3s1"
"""The Kubernetes version CI checks the manifests against (kubeconform) is this one's."""
DASHBOARD_PORT = 8080
API_PORT = 6550
BASE = "k8s/base"
SCENARIOS = "k8s/scenarios"
BYPASS = "k8s/bypass"
BYPASS_JOB = "bypass-check"
BYPASS_SECONDS = 180
"""The bypass check's activeDeadlineSeconds, and a minute to report."""
LOAD = "k8s/load"
LOAD_JOB = "gateway-load"
LOAD_SECONDS = 360
"""The load's activeDeadlineSeconds, and a minute to report."""
AUTOSCALER = "horizontalpodautoscalers.v2.autoscaling"
"""The API version the manifest uses, so its answer always has the same shape."""
SETTLE_SECONDS = 600
"""How long the autoscaler may take to have CPU figures and run its fewest copies: it
removes copies two minutes after the load has gone (k8s/base/gateway.yaml)."""
RELEASED = "risk-engine"
"""The Deployment AT-15 releases a new image to; its container has the same name."""
OLD_IMAGE = "agentsentinel/risk-engine:local"
NEW_IMAGE = "agentsentinel/risk-engine:next"
WRONG_IMAGE = "agentsentinel/opa:local"
"""Released by mistake in AT-15: OPA's image starts and keeps running, but never
answers the risk engine's health checks. "up" has loaded it already."""
ROLLOUT_SECONDS = 300
"""How long Kubernetes may take to replace both copies."""
WRONG_SECONDS = 45
"""How long the wrong image is watched, to see that it replaces nothing."""
SETUP_JOBS = "app.kubernetes.io/component=setup"
SCENARIO_JOB = "vera"
TOOLS = ("docker", "k3d", "kubectl")
NODE = f"k3d-{CLUSTER}-server-0"
"""The cluster's one node: a Docker container that runs k3s and its containerd."""

SETUP_SECONDS = 900
"""How long the setup jobs may take; their activeDeadlineSeconds is the same."""
SCENARIO_SECONDS = 960
"""How long Vera's job may take: its activeDeadlineSeconds, and a minute to report."""
ROLLOUT_TIMEOUT = "300s"
GATEWAY_SECONDS = 180
"""How long the gateway may take to be ready once its pod runs."""
POD_SECONDS = 120
POLL_SECONDS = 5
HEALED = ("risk-engine", "gateway")
"""The Deployments AT-14 deletes a pod of: the risk engine first, while the gateway
can watch whether the risk engine keeps answering."""
HEAL_SECONDS = 180
"""How long Kubernetes may take to replace a deleted pod and make it ready."""
HEAL_POLL_SECONDS = 2

BANK_FROM_GATEWAY = """\
import os, urllib.request
urllib.request.urlopen(os.environ['BANK_URL'] + '/readyz', timeout=5)
"""
"""Run inside the gateway's pod: fails unless the bank answers the gateway."""
SCENARIO_POD = f"batch.kubernetes.io/job-name={SCENARIO_JOB}"

READYZ = """\
import http.client
connection = http.client.HTTPConnection('127.0.0.1', 8000, timeout=10)
connection.request('GET', '/readyz')
answer = connection.getresponse()
print(answer.read().decode())
raise SystemExit(0 if answer.status == 200 else 1)
"""
"""Run inside the gateway's pod: prints its readiness and fails unless it is ready."""

SETTING = re.compile(r"^([A-Z][A-Z0-9_]*)=(.*)$", re.MULTILINE)
PLACEHOLDER = "replace-me"
IMAGE = re.compile(r"^\s+image:\s*(\S+)\s*$", re.MULTILINE)


class Failed(Exception):
    """A step failed. The message says what to do; the code is the exit code."""

    def __init__(self, message: str, code: int = 1) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Result:
    code: int
    out: str = ""


class Shell:
    """Runs a command from the repository root. Its output is shown as it comes,
    unless it is captured to be read; its errors are always shown."""

    def __init__(self, root: Path = ROOT) -> None:
        self.root = root

    def run(
        self, args: Sequence[str], *, stdin: str | None = None, capture: bool = False
    ) -> Result:
        program = shutil.which(args[0]) or args[0]
        completed = subprocess.run(
            [program, *args[1:]],
            cwd=self.root,
            input=stdin,
            text=True,
            encoding="utf-8",
            stdout=subprocess.PIPE if capture else None,
            check=False,
        )
        return Result(completed.returncode, completed.stdout if capture else "")

    def pipe(self, first: Sequence[str], second: Sequence[str]) -> Result:
        """Runs ``first | second``: the data passes straight from one to the other.
        The code is the first one's if it failed, otherwise the second one's."""
        producer = subprocess.Popen(
            [shutil.which(first[0]) or first[0], *first[1:]],
            cwd=self.root,
            stdout=subprocess.PIPE,
        )
        consumer = subprocess.Popen(
            [shutil.which(second[0]) or second[0], *second[1:]],
            cwd=self.root,
            stdin=producer.stdout,
        )
        producer.stdout.close()
        consumed = consumer.wait()
        produced = producer.wait()
        return Result(produced or consumed)


def kubectl(*args: str) -> list[str]:
    """A kubectl command that only ever acts on this cluster's namespace."""
    return ["kubectl", "--context", CONTEXT, "--namespace", NAMESPACE, *args]


def main(
    argv: Sequence[str] | None = None,
    *,
    shell: Shell | None = None,
    root: Path = ROOT,
    which: Callable[[str], str | None] = shutil.which,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    parser = argparse.ArgumentParser(
        prog="py k8s/cluster.py",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = parser.add_subparsers(dest="command", required=True)
    up_command = commands.add_parser("up", help="build, create or reuse, deploy, wait")
    up_command.add_argument(
        "--no-build",
        action="store_true",
        help="use the images already built instead of building them first",
    )
    commands.add_parser("scenarios", help="run Vera's scenarios in the cluster")
    commands.add_parser(
        "heal", help="AT-14: delete pods and watch Kubernetes replace them"
    )
    commands.add_parser("bypass", help="check the agent cannot reach the bank directly")
    commands.add_parser(
        "scale", help="load the gateway and watch the autoscaler add copies"
    )
    commands.add_parser(
        "rollout", help="AT-15: release a risk engine image and roll it back"
    )
    commands.add_parser("down", help="delete the cluster and everything in it")
    args = parser.parse_args(argv)

    shell = shell or Shell(root)
    try:
        missing = [tool for tool in TOOLS if which(tool) is None]
        if missing:
            raise Failed(
                f"{' and '.join(missing)} not found. Install it as k8s/README.md says, "
                "then open a new terminal.",
                2,
            )
        if args.command == "up":
            up(shell, root, build=not args.no_build, sleep=sleep, clock=clock)
        elif args.command == "scenarios":
            scenarios(shell, sleep=sleep, clock=clock)
        elif args.command == "heal":
            heal(shell, sleep=sleep, clock=clock)
        elif args.command == "bypass":
            bypass(shell, sleep=sleep, clock=clock)
        elif args.command == "scale":
            scale(shell, sleep=sleep, clock=clock)
        elif args.command == "rollout":
            rollout(shell, sleep=sleep, clock=clock)
        else:
            down(shell)
    except Failed as exc:
        print(exc, file=sys.stderr)
        return exc.code
    return 0


def up(
    shell: Shell,
    root: Path,
    *,
    build: bool,
    sleep: Callable[[float], None],
    clock: Callable[[], float],
) -> None:
    settings = read_settings(root)
    images = compose_images(root)
    if build:
        say("Building the images with Docker Compose")
        _check(shell.run(["docker", "compose", "--profile", "demo", "build"]))
    for image in images:
        if shell.run(["docker", "image", "inspect", image], capture=True).code == 0:
            continue
        if image.startswith("agentsentinel/"):
            raise Failed(f"The image {image} is missing. Run without --no-build.")
        say(f"Pulling {image}")
        _check(shell.run(["docker", "pull", image]))
    platform = docker_platform(shell)

    existed = cluster_exists(shell)
    if existed:
        say(f"Reusing the k3d cluster {CLUSTER}")
    else:
        say(f"Creating the k3d cluster {CLUSTER}")
        _check(
            shell.run(
                [
                    "k3d",
                    "cluster",
                    "create",
                    CLUSTER,
                    "--image",
                    K3S_IMAGE,
                    "--servers",
                    "1",
                    "--agents",
                    "0",
                    "--api-port",
                    f"127.0.0.1:{API_PORT}",
                    "--port",
                    f"127.0.0.1:{DASHBOARD_PORT}:80@loadbalancer",
                    "--wait",
                ]
            )
        )
    load_images(shell, images, platform)

    say("Deploying")
    _check(shell.run(kubectl("apply", "-f", f"{BASE}/namespace.yaml")))
    # Server-side apply keeps the values out of the last-applied annotation that a
    # client-side apply would add to the Secret.
    _check(
        shell.run(
            kubectl(
                "apply",
                "--server-side",
                "--force-conflicts",
                "--field-manager=agentsentinel-cluster",
                "-f",
                "-",
            ),
            stdin=secret_manifest(settings),
        )
    )
    _check(
        shell.run(
            kubectl("delete", "job", "--selector", SETUP_JOBS, "--ignore-not-found")
        )
    )
    _check(shell.run(kubectl("apply", "-k", BASE)))
    if existed:
        _check(shell.run(kubectl("rollout", "restart", "deployment")))

    say("Waiting for PostgreSQL")
    _waited(
        shell,
        shell.run(
            kubectl(
                "rollout",
                "status",
                "statefulset/postgres",
                f"--timeout={ROLLOUT_TIMEOUT}",
            )
        ),
    )
    say("Waiting for the setup jobs")
    wait_for_jobs(shell, SETUP_JOBS, SETUP_SECONDS, sleep=sleep, clock=clock, fail=True)
    say("Waiting for the services")
    names = shell.run(kubectl("get", "deployment", "--output", "name"), capture=True)
    _check(names)
    for name in names.out.split():
        _waited(
            shell,
            shell.run(
                kubectl("rollout", "status", name, f"--timeout={ROLLOUT_TIMEOUT}")
            ),
        )
    wait_for_gateway(shell, sleep=sleep, clock=clock)
    say(
        f"AgentSentinel is running. Staff sign in to the dashboard on "
        f"http://localhost:{DASHBOARD_PORT}"
    )


def scenarios(
    shell: Shell, *, sleep: Callable[[float], None], clock: Callable[[], float]
) -> None:
    if not cluster_exists(shell):
        raise Failed(f"There is no cluster {CLUSTER}. Run: py k8s/cluster.py up", 2)
    selector = f"app.kubernetes.io/name={SCENARIO_JOB}"
    wait_for_gateway(shell, sleep=sleep, clock=clock)
    _check(shell.run(kubectl("delete", "job", SCENARIO_JOB, "--ignore-not-found")))
    _check(shell.run(kubectl("apply", "-k", SCENARIOS)))
    say("Running Vera's scenarios")
    wait_for_pod(shell, SCENARIO_POD, sleep=sleep, clock=clock)
    shell.run(kubectl("logs", f"job/{SCENARIO_JOB}", "--container", "vera", "--follow"))
    states = wait_for_jobs(
        shell, selector, SCENARIO_SECONDS, sleep=sleep, clock=clock, fail=False
    )
    if states.get(SCENARIO_JOB) != "complete":
        raise Failed("Vera's scenarios failed. The results are above.")
    say("Every active scenario passed.")


def heal(
    shell: Shell, *, sleep: Callable[[float], None], clock: Callable[[], float]
) -> None:
    """AT-14: delete a risk engine pod, then a gateway pod, and check that each
    Deployment replaces it, with no help, within HEAL_SECONDS."""
    if not cluster_exists(shell):
        raise Failed(f"There is no cluster {CLUSTER}. Run: py k8s/cluster.py up", 2)
    wait_for_gateway(shell, sleep=sleep, clock=clock)
    for name in HEALED:
        replace_a_pod(shell, name, sleep=sleep, clock=clock)
    show_pods(shell)
    say("AT-14 passed: Kubernetes replaced every deleted pod on its own.")


def replace_a_pod(
    shell: Shell,
    name: str,
    *,
    sleep: Callable[[float], None],
    clock: Callable[[], float],
) -> None:
    desired = desired_replicas(shell, name)
    before = ready_pods(shell, name)
    if len(before) < desired:
        raise Failed(
            f"{name} has {len(before)} of {desired} pods ready, so the test cannot "
            "start. Run: py k8s/cluster.py up"
        )
    deleted = before[0]
    say(f"AT-14: deleting the {name} pod {deleted}")
    started = clock()
    _check(shell.run(kubectl("delete", "pod", deleted, "--wait=false")))
    checks = reached = 0
    while True:
        if name == "risk-engine":
            checks += 1
            reached += gateway_reaches(shell, "risk")
        ready = [pod for pod in ready_pods(shell, name) if pod != deleted]
        if len(ready) >= desired:
            new = ", ".join(pod for pod in ready if pod not in before)
            say(
                f"{name} is back to {desired} ready "
                f"{'pod' if desired == 1 else 'pods'} after "
                f"{clock() - started:.0f} seconds, with the new pod {new}"
            )
            if checks:
                say(
                    f"The gateway reached the risk engine in {reached} of {checks} "
                    "checks while the pod was replaced"
                )
            return
        if clock() - started >= HEAL_SECONDS:
            show_pods(shell)
            raise Failed(f"{name} was not restored within {HEAL_SECONDS} seconds.")
        sleep(HEAL_POLL_SECONDS)


def desired_replicas(shell: Shell, name: str) -> int:
    answer = shell.run(
        kubectl("get", "deployment", name, "--output", "json"), capture=True
    )
    _check(answer)
    return int(json.loads(answer.out)["spec"]["replicas"])


def ready_pods(shell: Shell, name: str) -> list[str]:
    """The names of the Deployment's pods that are ready and not being deleted."""
    answer = shell.run(
        kubectl(
            "get",
            "pods",
            "--selector",
            f"app.kubernetes.io/name={name}",
            "--output",
            "json",
        ),
        capture=True,
    )
    _check(answer)
    return sorted(
        pod["metadata"]["name"]
        for pod in json.loads(answer.out)["items"]
        if not pod["metadata"].get("deletionTimestamp") and is_ready(pod)
    )


def is_ready(pod: dict) -> bool:
    return any(
        condition.get("type") == "Ready" and condition.get("status") == "True"
        for condition in pod.get("status", {}).get("conditions") or []
    )


def gateway_reaches(shell: Shell, part: str) -> bool:
    """Whether the gateway's readiness answer says it reaches this part, such as
    "risk" for the risk engine."""
    answer = shell.run(
        kubectl(
            "exec",
            "deployment/gateway",
            "--container",
            "gateway",
            "--",
            "python",
            "-c",
            READYZ,
        ),
        capture=True,
    )
    try:
        return json.loads(answer.out).get(part) == "ready"
    except (ValueError, AttributeError):
        return False


def bypass(
    shell: Shell, *, sleep: Callable[[float], None], clock: Callable[[], float]
) -> None:
    """US-23a.3: from a pod the NetworkPolicy treats as the agent's, a direct call to
    the bank must fail while a call to the gateway works. First the gateway must reach
    the bank, so the failure shows the policy at work, not a bank that is down."""
    if not cluster_exists(shell):
        raise Failed(f"There is no cluster {CLUSTER}. Run: py k8s/cluster.py up", 2)
    wait_for_gateway(shell, sleep=sleep, clock=clock)
    control = shell.run(
        kubectl(
            "exec",
            "deployment/gateway",
            "--container",
            "gateway",
            "--",
            "python",
            "-c",
            BANK_FROM_GATEWAY,
        ),
        capture=True,
    )
    if control.code != 0:
        raise Failed(
            "The gateway cannot reach the bank, so the test would prove nothing. "
            f"Check the bank: kubectl logs -n {NAMESPACE} deployment/demo-bank"
        )
    say("From the gateway's pod, the bank answers")

    _check(shell.run(kubectl("delete", "job", BYPASS_JOB, "--ignore-not-found")))
    _check(shell.run(kubectl("apply", "-k", BYPASS)))
    states = wait_for_jobs(
        shell,
        f"app.kubernetes.io/name={BYPASS_JOB}",
        BYPASS_SECONDS,
        sleep=sleep,
        clock=clock,
        fail=False,
    )
    logs = shell.run(
        kubectl("logs", f"job/{BYPASS_JOB}", "--container", BYPASS_JOB), capture=True
    )
    try:
        found = json.loads(logs.out.strip().splitlines()[-1])
        bank, gateway = found["bank"], found["gateway"]
    except (ValueError, IndexError, KeyError, TypeError):
        raise Failed(
            f"The bypass check ({states.get(BYPASS_JOB, 'unknown')}) gave no result. "
            f"Its log: kubectl logs -n {NAMESPACE} job/{BYPASS_JOB}"
        ) from None

    say(f"From an agent pod, the bank directly: {describe(bank)}")
    say(f"From an agent pod, the gateway: {describe(gateway)}")
    if bank["outcome"] != "blocked":
        raise Failed(
            "The agent's pod is not cut off from the bank by the network: "
            f"{bank['outcome']}. The NetworkPolicy is not doing its job."
        )
    if gateway["outcome"] != "reached":
        raise Failed("The agent's pod cannot reach the gateway either.")
    say(
        "Bypass test passed: the agent reaches the bank only through the gateway. "
        "Run py k8s/cluster.py scenarios to see her calls through the gateway work."
    )


def describe(attempt: dict) -> str:
    if attempt["outcome"] == "blocked":
        return f"blocked ({attempt['detail']}), though its name resolved to {attempt['address']}"
    if attempt["outcome"] == "reached":
        return "reached"
    return f"{attempt['outcome']} ({attempt['detail']})"


@dataclass(frozen=True)
class Autoscaler:
    """What the gateway's autoscaler is set to, and what it sees now."""

    lowest: int
    highest: int
    target: int
    """The CPU above which it adds copies, as a percentage of each copy's request."""
    cpu: int | None
    """The copies' average CPU on the same scale; None until it has been measured."""
    wanted: int


def scale(
    shell: Shell, *, sleep: Callable[[float], None], clock: Callable[[], float]
) -> None:
    """US-23b's second criterion: under load, when the gateway's CPU passes the target,
    the autoscaler adds copies, from two up to five. Then it removes them again."""
    if not cluster_exists(shell):
        raise Failed(f"There is no cluster {CLUSTER}. Run: py k8s/cluster.py up", 2)
    wait_for_gateway(shell, sleep=sleep, clock=clock)
    say("Waiting for the autoscaler to measure the gateway's CPU")
    before = wait_until_settled(shell, sleep=sleep, clock=clock)
    say(
        f"Before the load: {before.lowest} copies, CPU at {before.cpu}% of their "
        f"request. Above {before.target}% the autoscaler adds copies, up to "
        f"{before.highest}"
    )

    _check(shell.run(kubectl("delete", "job", LOAD_JOB, "--ignore-not-found")))
    _check(shell.run(kubectl("apply", "-k", LOAD)))
    wait_for_pod(
        shell, f"batch.kubernetes.io/job-name={LOAD_JOB}", sleep=sleep, clock=clock
    )
    say("Load on the gateway for three minutes")
    most, peak = watch_the_load(shell, before, sleep=sleep, clock=clock)
    ended = clock()
    shell.run(kubectl("get", "hpa", "gateway"))
    show_pods(shell)
    report_the_load(shell)
    if most <= before.lowest:
        raise Failed(
            f"The autoscaler added no copies. CPU reached {peak}% of the request, and "
            f"it adds copies above {before.target}%."
        )

    say("Waiting for the autoscaler to remove the copies it added")
    wait_until_settled(shell, sleep=sleep, clock=clock)
    say(f"Back to {before.lowest} copies {clock() - ended:.0f} seconds after the load")
    say(
        f"Scaling test passed: under load CPU reached {peak}% of the request, the "
        f"autoscaler took the gateway from {before.lowest} to {most} copies, and back "
        f"to {before.lowest} afterwards."
    )


def read_autoscaler(shell: Shell) -> Autoscaler:
    answer = shell.run(
        kubectl("get", AUTOSCALER, "gateway", "--output", "json"), capture=True
    )
    _check(answer)
    found = json.loads(answer.out)
    status = found.get("status") or {}
    (metric,) = found["spec"]["metrics"]
    cpu = None
    for measured in status.get("currentMetrics") or []:
        current = (measured.get("resource") or {}).get("current") or {}
        cpu = current.get("averageUtilization")
    return Autoscaler(
        lowest=found["spec"]["minReplicas"],
        highest=found["spec"]["maxReplicas"],
        target=metric["resource"]["target"]["averageUtilization"],
        cpu=cpu,
        wanted=status.get("desiredReplicas") or 0,
    )


def wait_until_settled(
    shell: Shell, *, sleep: Callable[[float], None], clock: Callable[[], float]
) -> Autoscaler:
    """Wait until the autoscaler has a CPU figure, wants its fewest copies, and exactly
    those are ready."""
    deadline = clock() + SETTLE_SECONDS
    while True:
        now = read_autoscaler(shell)
        ready = len(ready_pods(shell, "gateway"))
        if now.cpu is not None and now.wanted == now.lowest == ready:
            return now
        if clock() >= deadline:
            show_pods(shell)
            if now.cpu is None:
                raise Failed(
                    f"After {SETTLE_SECONDS} seconds the autoscaler has no CPU figure "
                    "for the gateway. It comes from metrics-server; see whether that "
                    f"runs: kubectl --context {CONTEXT} get pods -n kube-system"
                )
            raise Failed(
                f"After {SETTLE_SECONDS} seconds the gateway has {ready} copies ready "
                f"and the autoscaler wants {now.wanted}, not {now.lowest}. CPU is at "
                f"{now.cpu}% of the request."
            )
        sleep(POLL_SECONDS)


def watch_the_load(
    shell: Shell,
    before: Autoscaler,
    *,
    sleep: Callable[[float], None],
    clock: Callable[[], float],
) -> tuple[int, int]:
    """Show what the autoscaler sees and does until the load ends. Returns the most
    copies that were ready at once, and the highest CPU it measured."""
    started = clock()
    most, peak, last = before.lowest, before.cpu or 0, None
    while True:
        now = read_autoscaler(shell)
        ready = len(ready_pods(shell, "gateway"))
        most, peak = max(most, ready), max(peak, now.cpu or 0)
        if (now.cpu, now.wanted, ready) != last:
            last = (now.cpu, now.wanted, ready)
            cpu = "not measured" if now.cpu is None else f"{now.cpu}% of the request"
            say(
                f"{clock() - started:3.0f} s: CPU {cpu}, the autoscaler wants "
                f"{now.wanted} copies, {ready} ready"
            )
        states = job_states(shell, f"app.kubernetes.io/name={LOAD_JOB}")
        if states.get(LOAD_JOB) != "running":
            return most, peak
        if clock() - started >= LOAD_SECONDS:
            show_pods(shell)
            raise Failed(f"The load did not end within {LOAD_SECONDS} seconds.")
        sleep(POLL_SECONDS)


def report_the_load(shell: Shell) -> None:
    """Say what the load's requests got back. Every copy of its one request must come
    from the record of decisions the replicas share, never from a second decision."""
    logs = shell.run(
        kubectl("logs", f"job/{LOAD_JOB}", "--container", LOAD_JOB), capture=True
    )
    try:
        found = json.loads(logs.out.strip().splitlines()[-1])
        decision, answers = found["decision"], dict(found["answers"])
    except (ValueError, IndexError, KeyError, TypeError):
        raise Failed(
            "The load gave no result. Its log: "
            f"kubectl logs -n {NAMESPACE} job/{LOAD_JOB}"
        ) from None
    answered = answers.pop("answered from the record", 0)
    again = answers.pop("decided again", 0)
    if again:
        raise Failed(
            f"{again} copies of one request were decided again. The replicas are not "
            "sharing their record of decisions (ADR-028)."
        )
    if not answered:
        raise Failed(f"The gateway answered none of the load's requests: {answers}")
    say(
        f"The gateway decided the load's request once ({decision}) and answered "
        f"{answered} copies of it from the shared record"
    )
    if answers:
        others = ", ".join(f"{count} {what}" for what, count in sorted(answers.items()))
        say(f"Other answers: {others}")


@dataclass(frozen=True)
class Copy:
    """One of the risk engine's pods that is not being removed."""

    name: str
    image: str
    ready: bool
    running: bool
    """Its container has started; the health checks decide whether it is ready."""


class Availability:
    """Whether the gateway reaches the risk engine, looked at again and again while the
    copies change. Two misses in a row are a gap in the service, so the test fails."""

    def __init__(self, shell: Shell) -> None:
        self._shell = shell
        self._missed = 0
        self.checks = self.reached = 0

    def check(self) -> None:
        self.checks += 1
        if gateway_reaches(self._shell, "risk"):
            self.reached += 1
            self._missed = 0
            return
        self._missed += 1
        if self._missed == 2:
            raise Failed(
                "The gateway could not reach the risk engine twice in a row, so the "
                "service did not stay available."
            )


def rollout(
    shell: Shell, *, sleep: Callable[[float], None], clock: Callable[[], float]
) -> None:
    """AT-15: release a new risk engine image, then roll it back. Then release a wrong
    image: its health checks must stop it replacing a copy that works, and rolling back
    must remove it. The gateway must reach the risk engine throughout."""
    if not cluster_exists(shell):
        raise Failed(f"There is no cluster {CLUSTER}. Run: py k8s/cluster.py up", 2)
    wait_for_gateway(shell, sleep=sleep, clock=clock)
    desired = desired_replicas(shell, RELEASED)
    if not runs_only(copies(shell), OLD_IMAGE, desired):
        show_pods(shell)
        raise Failed(
            f"The risk engine does not have {desired} ready copies of {OLD_IMAGE}, so "
            "the test cannot start. Run: py k8s/cluster.py up"
        )

    say(f"Building the new image {NEW_IMAGE}")
    # The label makes it a different image even when the code has not changed. Without
    # a provenance record it is stored as Compose stores the others, so it loads alike.
    _check(
        shell.run(
            [
                "docker",
                "build",
                "--file",
                "services/risk-engine/Dockerfile",
                "--label",
                "org.opencontainers.image.version=next",
                "--provenance=false",
                "--tag",
                NEW_IMAGE,
                ".",
            ]
        )
    )
    load_images(shell, [NEW_IMAGE], docker_platform(shell))

    service = Availability(shell)
    watch = {"sleep": sleep, "clock": clock}
    undo = kubectl("rollout", "undo", f"deployment/{RELEASED}")
    try:
        say(f"AT-15: releasing {NEW_IMAGE}")
        _check(shell.run(set_image(NEW_IMAGE)))
        took = watch_the_rollout(shell, service, NEW_IMAGE, desired, **watch)
        say(f"The new image runs in every copy after {took:.0f} seconds, all ready")
        show_releases(shell)

        say("AT-15: rolling back")
        _check(shell.run(undo))
        took = watch_the_rollout(shell, service, OLD_IMAGE, desired, **watch)
        say(f"The old image is back in every copy after {took:.0f} seconds")

        say(f"AT-15: releasing a wrong image, {WRONG_IMAGE}")
        _check(shell.run(set_image(WRONG_IMAGE)))
        watch_the_wrong_image(shell, service, desired, **watch)
        show_releases(shell)

        say("AT-15: rolling back the wrong image")
        _check(shell.run(undo))
        took = watch_the_rollout(shell, service, OLD_IMAGE, desired, **watch)
        say(f"Only the old image runs again after {took:.0f} seconds")
    except Failed:
        show_releases(shell)
        say(f"Putting the risk engine back on {OLD_IMAGE}")
        shell.run(set_image(OLD_IMAGE))
        raise
    show_releases(shell)
    say(
        f"The gateway reached the risk engine in {service.reached} of "
        f"{service.checks} checks along the way"
    )
    say(
        "AT-15 passed: the new image rolled out with its health checks passing, "
        "rolling back restored the old one, and a wrong image replaced nothing."
    )


def set_image(image: str) -> list[str]:
    return kubectl("set", "image", f"deployment/{RELEASED}", f"{RELEASED}={image}")


def copies(shell: Shell) -> list[Copy]:
    """The risk engine's pods, without those being removed."""
    answer = shell.run(
        kubectl(
            "get",
            "pods",
            "--selector",
            f"app.kubernetes.io/name={RELEASED}",
            "--output",
            "json",
        ),
        capture=True,
    )
    _check(answer)
    return [
        Copy(
            name=pod["metadata"]["name"],
            image=pod["spec"]["containers"][0]["image"],
            ready=is_ready(pod),
            running=any(
                "running" in (container.get("state") or {})
                for container in pod.get("status", {}).get("containerStatuses") or []
            ),
        )
        for pod in json.loads(answer.out)["items"]
        if not pod["metadata"].get("deletionTimestamp")
    ]


def runs_only(found: Sequence[Copy], image: str, desired: int) -> bool:
    """Every copy runs this image and is ready, and there are as many as asked for."""
    return len(found) == desired and all(
        copy.image == image and copy.ready for copy in found
    )


def watch_the_rollout(
    shell: Shell,
    service: Availability,
    image: str,
    desired: int,
    *,
    sleep: Callable[[float], None],
    clock: Callable[[], float],
) -> float:
    """Show the copies at each change until only ready copies of this image are left.
    Returns how many seconds that took."""
    started = clock()
    last = None
    while True:
        service.check()
        found = copies(shell)
        now = describe_copies(found)
        if now != last:
            say(f"{clock() - started:3.0f} s: {now}")
            last = now
        if runs_only(found, image, desired):
            return clock() - started
        if clock() - started >= ROLLOUT_SECONDS:
            raise Failed(
                f"{image} was not in every copy, ready, within {ROLLOUT_SECONDS} "
                "seconds."
            )
        sleep(HEAL_POLL_SECONDS)


def watch_the_wrong_image(
    shell: Shell,
    service: Availability,
    desired: int,
    *,
    sleep: Callable[[float], None],
    clock: Callable[[], float],
) -> None:
    """Watch the wrong image for WRONG_SECONDS from when its container starts. It must
    never be ready, and must not replace a copy that is."""
    asked = clock()
    started = last = None
    while True:
        service.check()
        found = copies(shell)
        now = describe_copies(found)
        if now != last:
            say(f"{clock() - asked:3.0f} s: {now}")
            last = now
        wrong = [copy for copy in found if copy.image == WRONG_IMAGE]
        if any(copy.ready for copy in wrong):
            raise Failed(f"{WRONG_IMAGE} passed the risk engine's health checks.")
        if sum(copy.ready for copy in found) < desired:
            raise Failed(
                f"Fewer than {desired} copies were ready while the wrong image was out."
            )
        if started is None and any(copy.running for copy in wrong):
            started = clock()
        if started is not None and clock() - started >= WRONG_SECONDS:
            say(
                f"The wrong image ran for {clock() - started:.0f} seconds and never "
                f"passed its health checks, so the {desired} old copies stayed"
            )
            return
        if clock() - asked >= ROLLOUT_SECONDS:
            raise Failed(
                f"The wrong image did not start within {ROLLOUT_SECONDS} seconds, so "
                "its health checks were not tested."
            )
        sleep(HEAL_POLL_SECONDS)


def describe_copies(found: Sequence[Copy]) -> str:
    """Each image, with how many of its copies are ready, such as
    "agentsentinel/risk-engine:next 1 of 2 ready"."""
    if not found:
        return "no copies"
    images = dict.fromkeys(copy.image for copy in found)
    return ", ".join(
        f"{image} {sum(copy.ready for copy in found if copy.image == image)} of "
        f"{sum(copy.image == image for copy in found)} ready"
        for image in sorted(images)
    )


def show_releases(shell: Shell) -> None:
    """The risk engine's releases, each with its image and how many copies it has, and
    its pods."""
    for kind in ("replicasets", "pods"):
        shell.run(
            kubectl(
                "get",
                kind,
                "--selector",
                f"app.kubernetes.io/name={RELEASED}",
                *(["--output", "wide"] if kind == "replicasets" else []),
            )
        )


def down(shell: Shell) -> None:
    if not cluster_exists(shell):
        say(f"There is no cluster {CLUSTER}.")
        return
    say(f"Deleting the k3d cluster {CLUSTER}")
    _check(shell.run(["k3d", "cluster", "delete", CLUSTER]))


def wait_for_jobs(
    shell: Shell,
    selector: str,
    seconds: float,
    *,
    sleep: Callable[[float], None],
    clock: Callable[[], float],
    fail: bool,
) -> dict[str, str]:
    """Wait until every job the selector finds has finished. With ``fail``, a job that
    failed shows its logs and stops the run; otherwise the states are returned."""
    deadline = clock() + seconds
    while True:
        states = job_states(shell, selector)
        failed = sorted(name for name, state in states.items() if state == "failed")
        if failed and fail:
            for name in failed:
                shell.run(kubectl("logs", f"job/{name}", "--all-containers"))
            raise Failed(f"Setup failed: {', '.join(failed)}. Its logs are above.")
        if states and all(state != "running" for state in states.values()):
            return states
        if clock() >= deadline:
            show_pods(shell)
            raise Failed(
                f"Still waiting after {seconds:.0f} seconds for: "
                + ", ".join(
                    sorted(name for name, s in states.items() if s == "running")
                )
            )
        sleep(POLL_SECONDS)


def wait_for_gateway(
    shell: Shell, *, sleep: Callable[[float], None], clock: Callable[[], float]
) -> None:
    """Ask the gateway, from inside its pod, until it says it is ready. Each new
    answer is shown, so a part that is unavailable (the audit trail or the bank
    policy) is named."""
    say("Asking the gateway whether it is ready")
    deadline = clock() + GATEWAY_SECONDS
    last = None
    while True:
        answer = shell.run(
            kubectl(
                "exec",
                "deployment/gateway",
                "--container",
                "gateway",
                "--",
                "python",
                "-c",
                READYZ,
            ),
            capture=True,
        )
        if answer.code == 0:
            say("The gateway is ready")
            return
        text = answer.out.strip() or "no answer"
        if text != last:
            say(f"Not ready yet: {text}")
            last = text
        if clock() >= deadline:
            show_pods(shell)
            raise Failed(
                f"The gateway was not ready after {GATEWAY_SECONDS} seconds. Its "
                f"last answer is above. Its log: kubectl logs -n {NAMESPACE} "
                "deployment/gateway"
            )
        sleep(POLL_SECONDS)


def wait_for_pod(
    shell: Shell,
    selector: str,
    *,
    sleep: Callable[[float], None],
    clock: Callable[[], float],
) -> None:
    """Wait until the selector's pod has started its main container, or finished."""
    deadline = clock() + POD_SECONDS
    while True:
        listed = shell.run(
            kubectl("get", "pods", "--selector", selector, "--output", "json"),
            capture=True,
        )
        _check(listed)
        phases = {
            pod.get("status", {}).get("phase")
            for pod in json.loads(listed.out)["items"]
        }
        if phases & {"Running", "Succeeded", "Failed"}:
            return
        if clock() >= deadline:
            show_pods(shell)
            raise Failed(
                f"The pod did not start within {POD_SECONDS} seconds. To see why: "
                f"kubectl describe pod -n {NAMESPACE} --selector {selector}"
            )
        sleep(POLL_SECONDS)


def load_images(shell: Shell, images: Sequence[str], platform: str) -> None:
    """Copy each image into the cluster's node, for this machine's platform only,
    then check that every one arrived.

    Not k3d image import: it asks containerd for every platform an image lists, and
    Docker Desktop keeps only its own platform's layers of an image it pulled, so the
    import fails ("content digest ... not found") while k3d reports success.
    """
    for image in images:
        say(f"Loading {image} into the cluster")
        _check(
            shell.pipe(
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
        )
    listed = shell.run(
        [
            "docker",
            "exec",
            NODE,
            "ctr",
            "--namespace",
            "k8s.io",
            "images",
            "list",
            "--quiet",
        ],
        capture=True,
    )
    _check(listed)
    present = set(listed.out.split())
    missing = [image for image in images if containerd_name(image) not in present]
    if missing:
        raise Failed(f"These images did not reach the cluster: {', '.join(missing)}")


def containerd_name(image: str) -> str:
    """The full name containerd gives an image from Docker Hub."""
    first = image.split("/", 1)[0]
    if "/" in image and ("." in first or ":" in first or first == "localhost"):
        return image
    return f"docker.io/{image}" if "/" in image else f"docker.io/library/{image}"


def docker_platform(shell: Shell) -> str:
    """The platform Docker runs containers for, such as linux/amd64."""
    answer = shell.run(
        ["docker", "version", "--format", "{{.Server.Os}}/{{.Server.Arch}}"],
        capture=True,
    )
    _check(answer)
    platform = answer.out.strip()
    if not re.fullmatch(r"[a-z0-9]+/[a-z0-9_]+", platform):
        raise Failed(f"Docker named an unexpected platform: {platform!r}")
    return platform


def show_pods(shell: Shell) -> None:
    shell.run(kubectl("get", "pods"))


def job_states(shell: Shell, selector: str) -> dict[str, str]:
    """Each job the selector finds: "running", "complete" or "failed"."""
    listed = shell.run(
        kubectl("get", "jobs", "--selector", selector, "--output", "json"),
        capture=True,
    )
    _check(listed)
    return {
        job["metadata"]["name"]: job_state(job)
        for job in json.loads(listed.out)["items"]
    }


def job_state(job: dict) -> str:
    for condition in job.get("status", {}).get("conditions") or []:
        if condition.get("status") != "True":
            continue
        if condition.get("type") == "Complete":
            return "complete"
        if condition.get("type") == "Failed":
            return "failed"
    return "running"


def cluster_exists(shell: Shell) -> bool:
    listed = shell.run(["k3d", "cluster", "list", "--output", "json"], capture=True)
    _check(listed)
    return any(
        cluster.get("name") == CLUSTER for cluster in json.loads(listed.out or "[]")
    )


def read_settings(root: Path) -> dict[str, str]:
    """Every setting in .env.example, with its value from .env."""
    env_file = root / ".env"
    if not env_file.exists():
        raise Failed("There is no .env. Run: py tools/dev/make_env.py", 2)
    names = [
        match.group(1)
        for match in SETTING.finditer(
            (root / ".env.example").read_text(encoding="utf-8")
        )
    ]
    values = {
        match.group(1): match.group(2).rstrip("\r")
        for match in SETTING.finditer(env_file.read_text(encoding="utf-8"))
    }
    missing = [name for name in names if name not in values]
    if missing:
        raise Failed(
            f".env lacks {', '.join(missing)}. Run: py tools/dev/make_env.py --update",
            2,
        )
    unset = [name for name in names if values[name] == PLACEHOLDER]
    if unset:
        raise Failed(f".env still has {PLACEHOLDER} for {', '.join(unset)}.", 2)
    return {name: values[name] for name in names}


def secret_manifest(settings: dict[str, str]) -> str:
    return json.dumps(
        {
            "apiVersion": "v1",
            "kind": "Secret",
            "metadata": {
                "name": SECRET,
                "namespace": NAMESPACE,
                "labels": {"app.kubernetes.io/part-of": "agentsentinel"},
            },
            "type": "Opaque",
            "data": {
                name: base64.b64encode(value.encode("utf-8")).decode("ascii")
                for name, value in settings.items()
            },
        }
    )


def compose_images(root: Path) -> list[str]:
    """Every image docker-compose.yml runs, in order: the cluster runs the same ones."""
    text = (root / "docker-compose.yml").read_text(encoding="utf-8")
    return list(dict.fromkeys(IMAGE.findall(text)))


def say(message: str) -> None:
    print(f"==> {message}", flush=True)


def _check(result: Result) -> None:
    if result.code != 0:
        raise Failed("The command above failed.", result.code)


def _waited(shell: Shell, result: Result) -> None:
    """Like _check, for a wait: a failed wait shows the pods, so the one that is not
    running, and why (ErrImageNeverPull, CrashLoopBackOff, Pending), can be seen."""
    if result.code != 0:
        show_pods(shell)
        raise Failed(
            "The wait above failed. The pods are listed above; to see why one is not "
            f"running: kubectl describe pod -n {NAMESPACE} <pod name>",
            result.code,
        )


if __name__ == "__main__":
    sys.exit(main())
