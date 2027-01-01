# Kubernetes profile

AgentSentinel on a local k3d cluster: the same images, service names, ports and settings as Docker Compose, run by Kubernetes. It is where the project shows orchestration (ADR-006): resource limits, probes, self-healing, NetworkPolicy that stops Vera reaching the bank directly, a gateway that scales with its load, and rolling updates that can be undone. The public demo runs on Render, which is not Kubernetes.

| | |
|---|---|
| First built in | Sprint 3 |
| Stories | US-23a (#219 the manifests, #222 the cluster script and kubeconform in CI, #220 probes and self-healing, #221 NetworkPolicy and the bypass test), US-23b (#223 the shared record of decisions, #224 the autoscaler, #225 rolling updates and rollback); later US-09 (metrics) |
| Requirements | FR-09, FR-19; NFR-01, NFR-04, NFR-05, NFR-10, NFR-14 |
| Decision records | [ADR-026](../docs/adr/ADR-026-kubernetes-profile.md), [ADR-028](../docs/adr/ADR-028-shared-decision-record.md) (more than one gateway); both profiles in [ADR-006](../docs/adr/ADR-006-dual-deployment-profile.md) |

## What runs

Everything is in the namespace `agentsentinel`.

| Kubernetes object | From Compose | Copies | Notes |
|---|---|---|---|
| StatefulSet `postgres` | `postgres` | 1 | pgvector, with a 1 GiB volume that survives the pod |
| Jobs `audit-setup`, `rag-setup`, `approval-setup` | `audit`, `rag-setup`, `approval-setup` | | Each waits for PostgreSQL, then sets up its schema and role |
| Deployment `opa` | `opa` | 1 | The bank's policy bundle |
| Deployment `demo-bank` | `demo-bank` | 1 | One copy: the bank keeps its data in memory (ADR-011) |
| Deployment `risk-engine` | `risk-engine` | 2 | No state, so one keeps answering while the other is replaced. A new image replaces them one at a time (see Rolling updates) |
| Deployment `rag-service` | `rag-service` | 1 | |
| Deployment `approval-service` | `approval-service` | 1 | |
| Deployment and HorizontalPodAutoscaler `gateway` | `gateway` | 2 to 5 | The autoscaler sets how many. They share their record of decisions in PostgreSQL, so a request that reaches two is decided once (ADR-028), and the others keep answering while one is replaced |
| Deployment `dashboard` and Ingress `dashboard` | `dashboard` | 1 | The only way in from outside: http://localhost:8080 |
| Job `vera` (in `scenarios/`) | `vera` | | Vera's scenarios, run on demand |
| Job `bypass-check` (in `bypass/`) | | | The bypass test, run on demand |
| Job `gateway-load` (in `load/`) | | | The load for the scaling test, run on demand |

Each service has a Service of the same name and port as in Compose, so every address is the same: the gateway calls `http://demo-bank:8001` in both profiles. Every container has CPU and memory requests and limits; each service is limited to 512 MiB, the size of a Render free instance (ADR-009). The application containers are hardened as in Compose: they run as a user other than root, on a read-only filesystem with a writable `/tmp`, with no privilege escalation and every capability dropped. No pod gets a service account token.

## Probes

Every service has three probes, so Kubernetes knows when to send it traffic and when to restart it (NFR-04):

| Probe | Asks | Then |
|---|---|---|
| Startup | `/healthz` (OPA: `/health`) every 5 seconds, for up to two minutes | Until it answers, the other two wait, so a service loading its model is not restarted |
| Liveness | `/healthz` (OPA: `/health`) every 10 seconds | Restarted after 30 seconds without an answer. It asks only the service itself, never another one, so a service is not restarted because something it depends on is down |
| Readiness | The same check as its Compose health check: `/readyz` (OPA: `/health?bundles=true`), every 5 seconds with 3 to answer | Not ready after three misses: its Service stops sending it traffic until it answers again |

What "ready" means is each service's own rule, as in Compose. The gateway is ready when the audit trail can be written and the bank policy answers; the risk engine, the explanation service, the approval service and the demo bank are reported but do not decide it (ADR-018, ADR-019, ADR-020, US-09.5). It answers within a second and a half even when one of them does not, so the probe hears what is missing. PostgreSQL is checked with `pg_isready` over TCP on 127.0.0.1, and has five minutes for its first start. The setup jobs and Vera's job finish, so they have no probes.

## Scaling

The gateway is the one service every action passes through, so it is the one that scales (US-23b, NFR-05). Its HorizontalPodAutoscaler, in `base/gateway.yaml`, looks at the copies' average CPU every 15 seconds:

| Setting | Value | Why |
|---|---|---|
| Copies | 2 to 5 | US-23b's second criterion |
| Target | 70% of the CPU request, 140m of 200m for each copy | It adds copies long before one is busy. Measured on a development machine, a copy uses about 5m when idle, and a whole CPU at about 340 repeated requests a second |
| Adding copies | At once | Kubernetes' default. It ignores a difference of up to a tenth, so the first copy is added at about 77% |
| Removing copies | Two minutes after the load has gone | Kubernetes' default is five; two is still long enough that a short pause removes nothing |

The CPU figures come from metrics-server, which k3s runs already, so nothing more is installed. With all five copies and the load, the pods and k3s's own ask for less than two CPUs, so a small Docker Desktop can start them.

The gateway's Deployment gives no `replicas`, because a number there would undo the autoscaler's every time `up` applies the manifests. On a cluster made before the autoscaler, the first `up` therefore drops the gateway to one copy for a moment, until the autoscaler brings back the second.

A copy that is being removed keeps answering for five seconds while its Service stops sending it new connections, then finishes the requests it has.

## Rolling updates

A new risk engine image replaces its copies one at a time (US-23b, AT-15). Its Deployment sets `maxSurge: 1` and `maxUnavailable: 0`: Kubernetes starts one extra copy on the new image, and removes an old copy only once the new one passes its readiness check. So two copies answer throughout, and an image that never becomes ready replaces nothing: the release stops there, with the old copies still answering, until someone rolls it back. As in the gateway, a copy that is being removed keeps answering for five seconds first.

```
kubectl set image -n agentsentinel deployment/risk-engine risk-engine=<image>   # release
kubectl rollout undo -n agentsentinel deployment/risk-engine                    # go back
```

Kubernetes keeps each earlier release, so going back needs no build. `up` always puts the risk engine back on the image built from your files.

## NetworkPolicy

No pod accepts a connection unless a policy in `base/network-policies.yaml` names who may make it. Each service accepts only the pods that hold its address in their settings:

| Service | Accepts connections from |
|---|---|
| `demo-bank` | The gateway, and the dashboard's health panel. Never the agent. |
| `gateway` | The agent's pods, and the dashboard |
| `approval-service` | The gateway, the dashboard, and the agent's pods (the scenario runner signs in there as an administrator) |
| `opa`, `risk-engine`, `rag-service` | The gateway and the dashboard |
| `postgres` | The gateway, the approval service, the explanation service, the dashboard and the three setup jobs |
| `dashboard` | k3s's Traefik only, which serves the Ingress |

The agent's pods (label `app.kubernetes.io/component: agent`: Vera, the bypass check and the load) may connect only to the gateway, the approval service and the cluster's DNS. So two policies keep the agent from the bank: the bank's, and the agent's own. The kubelet's probes come from the pod's own node, which a policy never blocks. Outgoing connections from the other services are not limited, because the explanation service calls Groq on the internet when `GROQ_API_KEY` is set.

## Settings and secrets

- `base/settings.yaml` (ConfigMap `agentsentinel-settings`): the services' addresses and the settings that are not secret.
- Secret `agentsentinel`: every setting in `.env.example`, with its value from your `.env`. `cluster.py` builds it and hands it to kubectl on standard input; it is never written to a file, and no Secret is kept in this folder.
- Each container gets only the keys it needs, as in Compose. Database addresses are built in the manifest from the password, for example `postgresql://rag_service:$(RAG_DB_PASSWORD)@postgres:5432/agentsentinel`.

## Before you start

You need Docker Desktop running (Docker Engine 28 or later, for `docker image save --platform`), Python, and two commands:

| Command | Check | Install on Windows |
|---|---|---|
| kubectl | `kubectl version --client` | Often installed with Docker Desktop; otherwise `winget install -e --id Kubernetes.kubectl` |
| k3d 5 | `k3d version` | `choco install k3d` or `scoop install k3d` |

And a `.env`, as for Compose: `py tools/dev/make_env.py`.

## Run it

From the repository root:

```
py k8s/cluster.py up            # build the images, create the cluster, deploy, wait
py k8s/cluster.py scenarios     # run Vera's scenarios in the cluster
py k8s/cluster.py heal          # AT-14: delete pods and watch Kubernetes replace them
py k8s/cluster.py bypass        # check the agent cannot reach the bank directly
py k8s/cluster.py scale         # load the gateway and watch the autoscaler add copies
py k8s/cluster.py rollout       # AT-15: release a risk engine image and roll it back
py k8s/cluster.py down          # delete the cluster, its database included
```

`up` takes several minutes the first time. It:

1. Checks `.env` has every setting in `.env.example`.
2. Builds the images with `docker compose --profile demo build`, so both profiles run the same images (ADR-006). `--no-build` skips this.
3. Creates the k3d cluster `agentsentinel` (k3s v1.35.5, one node), with the Kubernetes API on 127.0.0.1:6550 and the dashboard on 127.0.0.1:8080. The next `up` reuses it.
4. Loads each image into the cluster's node for your machine's platform only (`docker image save --platform` into containerd's `ctr images import --platform`), then checks that every one arrived, so nothing is pulled from a registry. It does not use `k3d image import`: Docker Desktop keeps only your platform's layers of an image it pulled, so that import fails on PostgreSQL's image while k3d reports success.
5. Creates the Secret from `.env`, runs the setup jobs afresh and applies `base/`. On a cluster that already existed, it restarts every service so it runs the images just built.
6. Waits for PostgreSQL, the setup jobs and every service, then asks the gateway whether it is ready and prints the dashboard's address. Each new answer from the gateway is shown, so a part that is unavailable (the audit trail or the bank policy) is named. A wait that fails lists the pods, so the one that is not running can be seen.

Staff sign in to the dashboard on http://localhost:8080 with the same staff IDs and passwords as in Compose. It can take a minute after the first `up` before the cluster's Ingress answers.

`scenarios` first asks the gateway whether it is ready, then runs Vera's active scenarios as the Job `vera`, shows her results as they come and fails if any scenario fails. As in Compose, they expect a fresh stack: to run them again, `down` then `up`.

`heal` is AT-14. It deletes one of the risk engine's two pods, then one of the gateway's two, and passes when each Deployment has replaced the deleted pod with a new one that is ready, with no help, within three minutes. It shows how long each took, and, while the risk engine pod is replaced, how often the gateway still reached the risk engine: the other copy keeps answering. Run it after `up`; it changes no data, so `scenarios` can run before or after it.

`bypass` checks US-23a's second criterion. First, from the gateway's pod, it checks that the bank answers, so a failure later shows the policy at work, not a bank that is down. Then it runs the Job `bypass-check` (`bypass/`), which the policies treat exactly as Vera: her image and her agent label. Unlike Vera, it is given the bank's address. From there, a direct call to the bank must fail at the connection, after the bank's name resolved, while the gateway answers. `bypass` changes no data. `scenarios`, run on a fresh stack, then shows Vera's calls through the gateway working with the policies in place. The same attack on the Compose stack, where the bank itself has to refuse it, is `py tools/security/attack.py` ([tools/security](../tools/security/README.md)).

`scale` checks US-23b's second criterion. It waits until the autoscaler has a CPU figure and runs two copies, then runs the Job `gateway-load` (`load/`) for three minutes and shows, at each change, the CPU, how many copies the autoscaler wants and how many are ready. It passes when copies were added, and removed again after the load. It takes about seven minutes.

The load is one lookup, sent again and again from Vera's image under her agent label. The first is decided and run; the gateways answer every copy of it from the record they share. So the load costs CPU at every gateway, but it adds one action to the audit trail and cannot use up Vera's velocity limits or get her quarantined. `scale` fails if any copy was decided again, which tests US-23b's first criterion on the cluster too. It is not a measure of decision speed: US-27 does that with Locust. Run `scenarios` first if you need both, since they expect a fresh stack.

`rollout` is AT-15, US-23b's third criterion. It builds the risk engine as a new image, `agentsentinel/risk-engine:next`, loads it into the cluster, and then:

1. Releases the new image, and waits until it runs in both copies with their health checks passing.
2. Rolls back, and waits until the old image is back in both.
3. Releases a wrong image, OPA's, which starts but never answers the risk engine's health checks. For 45 seconds both old copies must stay ready and the wrong one must not.
4. Rolls that back too.

It shows how many copies of each image are ready at every change. Every few seconds it also asks the gateway whether it reaches the risk engine; two misses in a row fail the test, and the total is shown at the end. If a step fails, it puts the old image back. The new image has the same code as the old one with a different label, so `rollout` changes no data and no decision, and can run before or after `scenarios`. It takes a few minutes.

`cluster.py` only ever acts on the context `k3d-agentsentinel` and the namespace `agentsentinel`. k3d makes `k3d-agentsentinel` your current kubectl context, so you can look around:

```
kubectl get pods -n agentsentinel
kubectl logs -n agentsentinel deployment/gateway
kubectl port-forward -n agentsentinel service/gateway 8000:8000
```

After a change to `.env`, run `down` and then `up`: the database keeps the passwords it was first given, as with `docker compose down -v`. You can run Compose and the cluster at the same time, but they need memory; stop one if your machine slows down.

## Checks

- CI renders `base/`, `scenarios/`, `bypass/` and `load/` with kustomize 5.8.1 (the one built into kubectl 1.36) and checks every resource against the Kubernetes 1.35 schemas with kubeconform, rejecting unknown fields.
- `tests/test_kubernetes_manifests.py` checks that every Compose service has its workload with the same image, command and settings, and that the rules above hold.
- `tests/test_kubernetes_cluster.py` checks the commands `cluster.py` runs, and that no secret appears in them.
- `tests/test_kubernetes_manifests.py` also checks that each service's readiness probe asks what its Compose health check asks, and that no liveness probe asks another service.
- It compares the NetworkPolicy with every pod's settings: each pod can connect to every service it has an address for, and to no other. It also checks that the bank's policy and the agent's policy each keep the agent from the bank on their own.
- `tests/acceptance/test_gateway_load.py` runs the load's script against the real gateway and checks that only its first request is decided.
- The cluster itself runs on your machine: `heal` (AT-14), `bypass`, `scale` and `rollout` (AT-15) are recorded for the sprint review.

## Rules for this folder

- Never commit a real Secret. `.gitignore` already blocks `k8s/**/secret*.yaml`, and the tests fail on any Secret here.
- Keep a service's image, command, settings, name and port the same as in `docker-compose.yml`; the tests compare them.
- NetworkPolicy must stop the agent from reaching the bank API directly. A new connection between services needs both the address in the caller's settings and a line in the callee's policy; the tests fail until both are there.
