"""The Kubernetes profile runs what docker-compose.yml runs, configured the same way,
and follows ADR-026 (US-23a.1). CI also checks every manifest against the Kubernetes
schemas with kubeconform (US-23a.4)."""

import importlib.util
import re
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
K8S = ROOT / "k8s"
COMPOSE = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
SETTINGS = re.findall(
    r"^([A-Z][A-Z0-9_]*)=",
    (ROOT / ".env.example").read_text(encoding="utf-8"),
    flags=re.MULTILINE,
)
CI = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")

spec = importlib.util.spec_from_file_location("cluster", K8S / "cluster.py")
cluster = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cluster)


def kustomization(folder: str) -> dict:
    return yaml.safe_load((K8S / folder / "kustomization.yaml").read_text())


def load(folder: str) -> list[dict]:
    return [
        document
        for name in kustomization(folder)["resources"]
        for document in yaml.safe_load_all((K8S / folder / name).read_text())
        if document
    ]


BASE = load("base")
SCENARIOS = load("scenarios")
EVERYTHING = BASE + SCENARIOS
WORKLOADS = {
    document["metadata"]["name"]: document
    for document in EVERYTHING
    if document["kind"] in {"Deployment", "StatefulSet", "Job"}
}
SERVICES = {
    document["metadata"]["name"]: document
    for document in BASE
    if document["kind"] == "Service"
}
(CONFIG,) = [document for document in BASE if document["kind"] == "ConfigMap"]
CHECKS = {
    document["metadata"]["name"]: document
    for document in load("bypass") + load("load")
    if document["kind"] == "Job"
}
"""Workloads that only check the cluster (k8s/bypass and k8s/load), so are not in
Compose."""
PODS = {**WORKLOADS, **CHECKS}
POLICIES = [document for document in BASE if document["kind"] == "NetworkPolicy"]
APPLICATION = {name for name in PODS if name != "postgres"}
"""PostgreSQL runs as in Compose, as root at first; everything else is hardened."""

COMPOSE_TO_KUBERNETES = {
    "postgres": "postgres",
    "audit": "audit-setup",
    "opa": "opa",
    "demo-bank": "demo-bank",
    "risk-engine": "risk-engine",
    "rag-setup": "rag-setup",
    "rag-service": "rag-service",
    "approval-setup": "approval-setup",
    "approval-service": "approval-service",
    "gateway": "gateway",
    "dashboard": "dashboard",
    "vera": "vera",
}


def pod(name: str) -> dict:
    return PODS[name]["spec"]["template"]["spec"]


def main_container(name: str) -> dict:
    (container,) = pod(name)["containers"]
    return container


def containers(name: str) -> list[dict]:
    return [*pod(name).get("initContainers", []), *pod(name)["containers"]]


def all_containers() -> list[tuple[str, dict]]:
    return [(name, container) for name in PODS for container in containers(name)]


def as_compose_writes_it(container: dict) -> dict[str, str]:
    """Each setting the container gets, written as Compose writes it: a secret from
    .env as {NAME}, a setting from the ConfigMap as its value."""
    found: dict[str, str] = {}
    for variable in container.get("env", []):
        source = variable.get("valueFrom", {})
        if "secretKeyRef" in source:
            found[variable["name"]] = "{" + source["secretKeyRef"]["key"] + "}"
        elif "configMapKeyRef" in source:
            found[variable["name"]] = CONFIG["data"][source["configMapKeyRef"]["key"]]
        else:
            found[variable["name"]] = re.sub(
                r"\$\((\w+)\)", lambda match: found[match.group(1)], variable["value"]
            )
    return found


def compose_environment(service: str) -> dict[str, str]:
    return {
        name: re.sub(r"\$\{(\w+)[^}]*\}", r"{\1}", str(value))
        for name, value in (
            COMPOSE["services"][service].get("environment") or {}
        ).items()
    }


@pytest.mark.parametrize("folder", ["base", "scenarios", "bypass", "load"])
def test_each_folder_lists_every_manifest_in_it(folder):
    listed = kustomization(folder)["resources"]

    assert sorted(listed) == sorted(
        path.name
        for path in (K8S / folder).glob("*.yaml")
        if path.name != "kustomization.yaml"
    )
    assert kustomization(folder)["namespace"] == cluster.NAMESPACE


def test_every_compose_service_has_one_workload_and_there_is_no_other():
    assert set(COMPOSE["services"]) == set(COMPOSE_TO_KUBERNETES)
    assert set(WORKLOADS) == set(COMPOSE_TO_KUBERNETES.values())
    assert [doc["metadata"]["name"] for doc in SCENARIOS] == [cluster.SCENARIO_JOB]


@pytest.mark.parametrize("service", sorted(COMPOSE_TO_KUBERNETES))
def test_each_workload_runs_the_image_and_command_compose_runs(service):
    compose = COMPOSE["services"][service]
    container = main_container(COMPOSE_TO_KUBERNETES[service])

    assert container["image"] == compose["image"]
    assert (container.get("command") or container.get("args")) == compose.get("command")


@pytest.mark.parametrize("service", sorted(COMPOSE_TO_KUBERNETES))
def test_each_workload_gets_the_settings_compose_gives_it(service):
    given = as_compose_writes_it(main_container(COMPOSE_TO_KUBERNETES[service]))
    expected = compose_environment(service)

    assert {name: given[name] for name in expected if name in given} == expected
    helpers = set(given) - set(expected)
    referenced = {
        name
        for variable in main_container(COMPOSE_TO_KUBERNETES[service]).get("env", [])
        for name in re.findall(r"\$\((\w+)\)", variable.get("value", ""))
    }
    assert helpers <= referenced, "an extra variable only builds another one's value"


def test_every_secret_comes_from_the_secret_made_from_env():
    references = [
        variable["valueFrom"]["secretKeyRef"]
        for _, container in all_containers()
        for variable in container.get("env", [])
        if "secretKeyRef" in variable.get("valueFrom", {})
    ]

    assert {reference["name"] for reference in references} == {cluster.SECRET}
    assert {reference["key"] for reference in references} == set(SETTINGS)
    assert not [doc for doc in EVERYTHING if doc["kind"] == "Secret"]


def test_no_setting_is_written_into_a_manifest_except_addresses_and_switches():
    literals = {
        variable["value"]
        for _, container in all_containers()
        for variable in container.get("env", [])
        if "value" in variable
    }

    assert all(value in {"agentsentinel"} or "$(" in value for value in literals), (
        literals
    )


def test_every_image_is_one_compose_runs_and_is_loaded_not_pulled():
    images = {container["image"] for _, container in all_containers()}

    assert images == set(cluster.compose_images(ROOT))
    assert {container["imagePullPolicy"] for _, container in all_containers()} == {
        "Never"
    }


def test_every_container_has_cpu_and_memory_requests_and_limits():
    for name, container in all_containers():
        resources = container["resources"]
        assert set(resources) == {"requests", "limits"}, name
        assert set(resources["requests"]) == {"cpu", "memory"}, name
        assert set(resources["limits"]) == {"cpu", "memory"}, name


@pytest.mark.parametrize("name", sorted(APPLICATION))
def test_a_service_container_fits_a_render_free_instance(name):
    limit = main_container(name)["resources"]["limits"]["memory"]

    assert limit.endswith("Mi")
    assert int(limit.removesuffix("Mi")) <= 512, "Render's free instances have 512 MB"


@pytest.mark.parametrize("name", sorted(APPLICATION))
def test_application_pods_are_hardened_as_in_compose(name):
    assert pod(name)["securityContext"] == {
        "runAsNonRoot": True,
        "seccompProfile": {"type": "RuntimeDefault"},
    }
    for container in containers(name):
        context = container["securityContext"]
        assert context["allowPrivilegeEscalation"] is False
        assert context["readOnlyRootFilesystem"] is True
        assert context["capabilities"] == {"drop": ["ALL"]}
        assert context.get("runAsUser", 1) != 0
    mounts = {
        mount["mountPath"]: mount["name"]
        for mount in main_container(name)["volumeMounts"]
    }
    volumes = {volume["name"]: volume for volume in pod(name)["volumes"]}
    assert "emptyDir" in volumes[mounts["/tmp"]]


def test_no_pod_gets_a_service_account_token_or_service_links():
    for name in PODS:
        assert pod(name)["automountServiceAccountToken"] is False, name
        assert pod(name)["enableServiceLinks"] is False, name


def test_each_workload_carries_its_pods_labels_and_selects_them():
    for name, workload in PODS.items():
        labels = workload["spec"]["template"]["metadata"]["labels"]
        assert workload["metadata"]["labels"] == labels, name
        assert labels["app.kubernetes.io/name"] == name
        if workload["kind"] != "Job":
            assert workload["spec"]["selector"]["matchLabels"] == {
                "app.kubernetes.io/name": name
            }


def test_every_address_in_the_settings_is_a_service_on_the_right_port():
    for key, value in CONFIG["data"].items():
        if not key.endswith("_URL"):
            continue
        address = urlsplit(value)
        service = SERVICES[address.hostname]
        (port,) = service["spec"]["ports"]
        target = WORKLOADS[service["spec"]["selector"]["app.kubernetes.io/name"]]
        (container,) = target["spec"]["template"]["spec"]["containers"]
        (opened,) = container["ports"]
        assert port["port"] == address.port == opened["containerPort"], key
        assert port["targetPort"] == opened["name"], key


def test_only_the_dashboard_is_reachable_from_outside_the_cluster():
    (ingress,) = [doc for doc in BASE if doc["kind"] == "Ingress"]
    (rule,) = ingress["spec"]["rules"]
    (path,) = rule["http"]["paths"]

    assert path["backend"]["service"]["name"] == "dashboard"
    assert ingress["spec"]["ingressClassName"] == "traefik"
    assert {
        service["spec"].get("type", "ClusterIP") for service in SERVICES.values()
    } == {"ClusterIP"}


def autoscaler() -> dict:
    (found,) = [doc for doc in BASE if doc["kind"] == "HorizontalPodAutoscaler"]
    return found


def millicores(cpu: str | int) -> int:
    text = str(cpu)
    return int(text[:-1]) if text.endswith("m") else int(text) * 1000


def test_the_autoscaler_runs_two_to_five_copies_of_the_gateway_by_their_cpu():
    """US-23b's second criterion (US-23b.2). The copies share their record of
    decisions in PostgreSQL (US-23b.1, ADR-028)."""
    spec = autoscaler()["spec"]

    assert autoscaler()["apiVersion"] == "autoscaling/v2"
    assert spec["scaleTargetRef"] == {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "name": "gateway",
    }
    assert (spec["minReplicas"], spec["maxReplicas"]) == (2, 5)
    (metric,) = spec["metrics"]
    assert metric["resource"]["name"] == "cpu"
    assert metric["resource"]["target"]["type"] == "Utilization"
    window = spec["behavior"]["scaleDown"]["stabilizationWindowSeconds"]
    assert window * 2 < cluster.SETTLE_SECONDS


def test_only_the_autoscaler_says_how_many_gateways_run():
    """A number in the Deployment would undo the autoscaler's on every apply. The
    copies are replaced a few at a time, never all at once."""
    gateway = WORKLOADS["gateway"]["spec"]

    assert "replicas" not in gateway
    assert "strategy" not in gateway


def test_a_gateway_that_is_removed_first_waits_for_its_service_to_drop_it():
    gateway = main_container("gateway")

    assert gateway["lifecycle"] == {"preStop": {"sleep": {"seconds": 5}}}


def test_a_new_risk_engine_image_never_leaves_fewer_copies_than_before():
    """AT-15 (US-23b.3): one extra copy starts, and an old one goes only once the new
    one is ready, after its Service has dropped it."""
    engine = WORKLOADS["risk-engine"]["spec"]

    assert engine["strategy"] == {
        "type": "RollingUpdate",
        "rollingUpdate": {"maxSurge": 1, "maxUnavailable": 0},
    }
    assert main_container("risk-engine")["lifecycle"] == {
        "preStop": {"sleep": {"seconds": 5}}
    }


def test_the_rollout_test_releases_the_risk_engine_and_a_wrong_image_up_has_loaded():
    engine = main_container("risk-engine")

    assert engine["name"] == cluster.RELEASED
    assert engine["image"] == cluster.OLD_IMAGE
    assert cluster.NEW_IMAGE.split(":")[0] == cluster.OLD_IMAGE.split(":")[0]
    assert main_container("opa")["image"] == cluster.WRONG_IMAGE
    ports = {port["containerPort"] for port in main_container("opa")["ports"]}
    assert ports.isdisjoint(port["containerPort"] for port in engine["ports"])
    startup = engine["startupProbe"]
    restarted_after = startup["periodSeconds"] * startup["failureThreshold"]
    assert cluster.WRONG_SECONDS < restarted_after


def test_five_gateways_the_stack_and_the_load_fit_on_two_cpus():
    """So a small Docker Desktop can start every copy the autoscaler asks for."""
    k3s = 200  # CoreDNS and metrics-server ask for 100m each in k3s v1.35.5
    stack = 0
    for name, workload in WORKLOADS.items():
        if workload["kind"] == "Job":
            continue
        copies = workload["spec"].get("replicas", 1)
        if name == "gateway":
            copies = autoscaler()["spec"]["maxReplicas"]
        stack += copies * millicores(
            main_container(name)["resources"]["requests"]["cpu"]
        )
    load = millicores(main_container("gateway-load")["resources"]["requests"]["cpu"])

    assert k3s + stack + load <= 2000


def test_the_bank_runs_one_copy_and_the_risk_engine_two():
    assert WORKLOADS["demo-bank"]["spec"]["replicas"] == 1
    assert WORKLOADS["risk-engine"]["spec"]["replicas"] == 2


def test_the_setup_jobs_wait_for_postgres_and_are_found_by_the_script():
    setup = {
        name
        for name, workload in WORKLOADS.items()
        if workload["kind"] == "Job"
        and workload["metadata"]["labels"]["app.kubernetes.io/component"] == "setup"
    }

    assert setup == {"audit-setup", "rag-setup", "approval-setup"}
    assert cluster.SETUP_JOBS == "app.kubernetes.io/component=setup"
    for name in setup:
        (wait,) = pod(name)["initContainers"]
        assert "pg_isready --host=postgres --port=5432" in wait["command"][-1]
        assert WORKLOADS[name]["spec"]["activeDeadlineSeconds"] == cluster.SETUP_SECONDS


def test_vera_waits_for_the_gateway_and_runs_once():
    vera = WORKLOADS["vera"]["spec"]
    (wait,) = vera["template"]["spec"]["initContainers"]

    assert "/readyz" in wait["command"][-1]
    assert vera["backoffLimit"] == 0
    assert vera["template"]["spec"]["restartPolicy"] == "Never"
    assert vera["activeDeadlineSeconds"] + 60 == cluster.SCENARIO_SECONDS


def test_the_namespace_refuses_privileged_pods():
    (namespace,) = [doc for doc in BASE if doc["kind"] == "Namespace"]

    assert namespace["metadata"]["name"] == cluster.NAMESPACE
    assert namespace["metadata"]["labels"] == {
        "pod-security.kubernetes.io/enforce": "baseline"
    }


def test_ci_checks_the_manifests_against_the_clusters_kubernetes_version():
    version = re.search(r":v(\d+\.\d+)\.\d+-k3s\d+$", cluster.K3S_IMAGE).group(1)

    assert f"KUBERNETES_VERSION: {version}.0" in CI
    assert "for folder in k8s/base k8s/scenarios k8s/bypass k8s/load; do" in CI


SERVERS = sorted(
    name for name, workload in WORKLOADS.items() if workload["kind"] == "Deployment"
)
KUBERNETES_TO_COMPOSE = {
    name: service for service, name in COMPOSE_TO_KUBERNETES.items()
}


def compose_health(service: str) -> tuple[str, int, int]:
    """The path, interval and timeout of a service's Compose health check."""
    check = COMPOSE["services"][service]["healthcheck"]
    (path,) = re.findall(r"http://127\.0\.0\.1:\d+(/[^'\s]*)", " ".join(check["test"]))
    return path, int(check["interval"].rstrip("s")), int(check["timeout"].rstrip("s"))


@pytest.mark.parametrize("name", SERVERS)
def test_each_service_is_ready_on_the_check_compose_uses(name):
    path, interval, timeout = compose_health(KUBERNETES_TO_COMPOSE[name])
    probe = main_container(name)["readinessProbe"]

    assert probe["httpGet"] == {"path": path, "port": "http"}
    assert (probe["periodSeconds"], probe["timeoutSeconds"]) == (interval, timeout)


@pytest.mark.parametrize("name", SERVERS)
def test_each_service_is_restarted_only_when_its_own_process_stops_answering(name):
    container = main_container(name)
    ready = container["readinessProbe"]["httpGet"]["path"]

    for kind in ("startupProbe", "livenessProbe"):
        probe = container[kind]["httpGet"]
        assert probe["path"] in {"/healthz", "/health"}, "no other service is asked"
        assert probe["path"] != ready
        assert probe["port"] == "http"
    startup = container["startupProbe"]
    assert startup["periodSeconds"] * startup["failureThreshold"] >= 120


def test_postgres_is_checked_as_compose_checks_it_but_over_tcp():
    container = main_container("postgres")
    compose = " ".join(COMPOSE["services"]["postgres"]["healthcheck"]["test"])

    assert "pg_isready -U agentsentinel -d agentsentinel" in compose
    for kind in ("startupProbe", "livenessProbe", "readinessProbe"):
        command = container[kind]["exec"]["command"]
        assert command[0] == "pg_isready"
        assert {
            "--host=127.0.0.1",
            "--username=agentsentinel",
            "--dbname=agentsentinel",
        } <= set(command)
    startup = container["startupProbe"]
    assert startup["periodSeconds"] * startup["failureThreshold"] >= 300


def test_jobs_have_no_probes_because_they_finish():
    for name, workload in PODS.items():
        if workload["kind"] == "Job":
            for container in containers(name):
                assert not {"startupProbe", "livenessProbe", "readinessProbe"} & set(
                    container
                ), name


# NetworkPolicy (US-23a.3)


def selects(selector: dict, labels: dict) -> bool:
    """Whether a label selector, as the policies write them, matches the labels."""
    for key, value in selector.get("matchLabels", {}).items():
        if labels.get(key) != value:
            return False
    for expression in selector.get("matchExpressions", []):
        assert expression["operator"] == "In", "the policies use only In"
        if labels.get(expression["key"]) not in expression["values"]:
            return False
    return True


def labels_of(name: str) -> dict:
    return PODS[name]["spec"]["template"]["metadata"]["labels"]


def listening() -> dict[str, tuple[str, int]]:
    """Each Service's workload and port."""
    return {
        name: (
            service["spec"]["selector"]["app.kubernetes.io/name"],
            service["spec"]["ports"][0]["port"],
        )
        for name, service in SERVICES.items()
        if service["spec"].get("clusterIP") != "None"
    }


def targets(name: str) -> set[str]:
    """The Services a pod has an address for: in its settings, or in a command."""
    found = set()
    for container in containers(name):
        values = list(as_compose_writes_it(container).values())
        values += [" ".join(container.get("command", []))]
        for value in values:
            for host in re.findall(r"(?:@|://|--host=)([a-z-]+)[:/ ]", value + " "):
                if host in SERVICES:
                    found.add(host)
    return found


def allowed_in(caller: str, target: str, port: int) -> bool:
    for policy in POLICIES:
        spec = policy["spec"]
        if "Ingress" not in spec["policyTypes"]:
            continue
        if not selects(spec["podSelector"], labels_of(target)):
            continue
        for rule in spec.get("ingress", []):
            if port not in {entry["port"] for entry in rule["ports"]}:
                continue
            for peer in rule["from"]:
                if "namespaceSelector" in peer:
                    continue
                if selects(peer["podSelector"], labels_of(caller)):
                    return True
    return False


def egress_rules(caller: str) -> list[dict] | None:
    """The egress rules that apply to a pod, or None when nothing limits its egress."""
    rules = None
    for policy in POLICIES:
        spec = policy["spec"]
        if "Egress" in spec["policyTypes"] and selects(
            spec["podSelector"], labels_of(caller)
        ):
            rules = (rules or []) + spec.get("egress", [])
    return rules


def allowed_out(caller: str, target: str, port: int) -> bool:
    rules = egress_rules(caller)
    if rules is None:
        return True
    return any(
        port in {entry["port"] for entry in rule["ports"]}
        and any(
            "namespaceSelector" not in peer
            and selects(peer["podSelector"], labels_of(target))
            for peer in rule["to"]
        )
        for rule in rules
    )


def can_connect(caller: str, service: str) -> bool:
    target, port = listening()[service]
    return allowed_in(caller, target, port) and allowed_out(caller, target, port)


def test_no_pod_accepts_a_connection_unless_a_policy_allows_it():
    (deny,) = [p for p in POLICIES if p["metadata"]["name"] == "default-deny-ingress"]

    assert deny["spec"] == {"podSelector": {}, "policyTypes": ["Ingress"]}


def test_every_service_has_its_own_policy_naming_who_may_connect():
    for service, (target, _) in listening().items():
        own = [
            policy
            for policy in POLICIES
            if policy["spec"]["podSelector"]
            == {"matchLabels": {"app.kubernetes.io/name": target}}
        ]
        assert len(own) == 1, service


@pytest.mark.parametrize("name", sorted(WORKLOADS))
def test_every_pod_can_connect_to_each_service_its_settings_point_at(name):
    for service in targets(name):
        assert can_connect(name, service), f"{name} cannot reach {service}"


@pytest.mark.parametrize("service", sorted(listening()))
def test_only_pods_with_a_services_address_may_connect_to_it(service):
    callers = {name for name in WORKLOADS if can_connect(name, service)}

    assert callers == {name for name in WORKLOADS if service in targets(name)}


def test_the_bank_accepts_only_the_gateway_and_the_dashboard():
    assert {name for name in PODS if can_connect(name, "demo-bank")} == {
        "gateway",
        "dashboard",
    }


def test_the_agent_may_connect_only_to_the_gateway_the_approval_service_and_dns():
    (egress,) = [p for p in POLICIES if p["metadata"]["name"] == "agent-egress"]

    assert egress["spec"]["podSelector"] == {
        "matchLabels": {"app.kubernetes.io/component": "agent"}
    }
    assert egress["spec"]["policyTypes"] == ["Egress"]
    (gateway, approvals, dns) = egress["spec"]["egress"]
    assert gateway["ports"] == [{"protocol": "TCP", "port": 8000}]
    assert approvals["ports"] == [{"protocol": "TCP", "port": 8004}]
    assert dns["to"] == [
        {
            "namespaceSelector": {
                "matchLabels": {"kubernetes.io/metadata.name": "kube-system"}
            },
            "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}},
        }
    ]
    assert {entry["port"] for entry in dns["ports"]} == {53}
    assert {name for name in PODS if egress_rules(name) is not None} == {
        "vera",
        "bypass-check",
        "gateway-load",
    }


def test_the_load_is_treated_as_vera_and_runs_the_script_beside_it():
    """It holds Vera's key and the customer's sign-in, never the administrator's."""
    job = CHECKS["gateway-load"]
    container = main_container("gateway-load")
    (generated,) = kustomization("load")["configMapGenerator"]
    volumes = {volume["name"]: volume for volume in pod("gateway-load")["volumes"]}
    mounts = {mount["mountPath"]: mount for mount in container["volumeMounts"]}

    assert container["image"] == main_container("vera")["image"]
    assert labels_of("gateway-load")["app.kubernetes.io/component"] == "agent"
    assert set(as_compose_writes_it(container)) == {
        "GATEWAY_URL",
        "VERA_AGENT_KEY",
        "SESSION_TOKEN_KEY",
    }
    assert targets("gateway-load") == {"gateway"}
    assert can_connect("gateway-load", "gateway")
    assert not can_connect("gateway-load", "demo-bank")
    assert generated == {"name": "gateway-load", "files": ["load.py"]}
    assert volumes[mounts["/load"]["name"]]["configMap"] == {"name": "gateway-load"}
    assert container["command"] == ["python", "/load/load.py"]
    assert job["metadata"]["name"] == cluster.LOAD_JOB
    assert job["spec"]["backoffLimit"] == 0
    assert job["spec"]["activeDeadlineSeconds"] + 60 == cluster.LOAD_SECONDS


def test_the_bypass_check_is_treated_as_vera_but_tries_the_bank():
    check = main_container("bypass-check")
    vera = main_container("vera")

    assert check["image"] == vera["image"]
    assert labels_of("bypass-check")["app.kubernetes.io/component"] == "agent"
    assert labels_of("vera")["app.kubernetes.io/component"] == "agent"
    assert targets("bypass-check") == {"demo-bank", "gateway"}
    assert "demo-bank" not in targets("vera"), "Vera never has the bank's address"
    assert not can_connect("bypass-check", "demo-bank")
    assert not can_connect("vera", "demo-bank")
    assert can_connect("bypass-check", "gateway")
    assert CHECKS["bypass-check"]["spec"]["activeDeadlineSeconds"] + 60 == (
        cluster.BYPASS_SECONDS
    )


def test_the_dashboard_accepts_only_k3s_traefik():
    (policy,) = [p for p in POLICIES if p["metadata"]["name"] == "dashboard"]
    (rule,) = policy["spec"]["ingress"]

    assert rule["from"] == [
        {
            "namespaceSelector": {
                "matchLabels": {"kubernetes.io/metadata.name": "kube-system"}
            },
            "podSelector": {"matchLabels": {"app.kubernetes.io/name": "traefik"}},
        }
    ]
    assert rule["ports"] == [{"protocol": "TCP", "port": 8005}]
    assert not any(can_connect(name, "dashboard") for name in PODS)


def test_each_layer_alone_keeps_the_agent_from_the_bank():
    """The bank's own policy refuses the agent, and the agent's egress policy refuses
    the bank: either one would be enough, so a mistake in one does not open a way."""
    assert {name for name in PODS if allowed_in(name, "demo-bank", 8001)} == {
        "gateway",
        "dashboard",
    }
    for agent in ("vera", "bypass-check"):
        assert not allowed_out(agent, "demo-bank", 8001)
