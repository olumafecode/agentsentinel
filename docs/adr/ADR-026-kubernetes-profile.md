# ADR-026: Kubernetes profile: k3d, Kustomize, and the same images and settings as Compose

| | |
|---|---|
| Status | Accepted; the gateway's one copy with `Recreate` is replaced by two by [ADR-028](ADR-028-shared-decision-record.md) |
| Date | 2026-12-18 |
| Deciders | Product Owner, Scrum Master, Code Owners |
| Requirements | FR-09, FR-19; NFR-01, NFR-04, NFR-05, NFR-10, NFR-14 |
| Stories | US-23a (#37), US-23b (#191) |

## Context

ADR-006 gives AgentSentinel two profiles built from the same images: the public demo on Render (ADR-009) and a local Kubernetes profile that shows orchestration. US-23a asks for that profile on a k3d cluster: a deleted gateway or risk engine pod comes back on its own (AT-14), and NetworkPolicy stops the agent's pod calling the bank directly while its calls through the gateway work. US-23b adds scaling and rolling updates on the same cluster.

The stack already runs in Docker Compose (US-20): PostgreSQL, three one-shot setup steps, seven services and Vera's scenario runner, with settings from `.env`. Two facts limit how it may run: the gateway keeps its record of decisions by correlation ID in its own process until US-23b.1 (ADR-012), and the demo bank keeps its data in memory (ADR-011). Sprint 3 planning chose Kustomize over Helm and planned kubeconform in CI, with the cluster itself run locally, because a cluster in CI would slow every pull request.

## Decision

- **k3d, pinned.** The cluster is k3s `v1.35.5-k3s1` in Docker, created by k3d with one node. k3s enforces NetworkPolicy with its built-in network policy controller and brings Traefik for Ingress and a local volume provisioner, so nothing is installed after the cluster starts.
- **Kustomize.** `k8s/base` holds the stack and `k8s/scenarios` holds Vera's scenario Job, which runs only on demand, as the `vera` service does in Compose. Nothing is templated.
- **The same images.** `docker compose --profile demo build` builds them. `cluster.py` streams each one, PostgreSQL's pgvector image included, from `docker image save --platform` into `ctr images import --platform` in the cluster's node, for the machine's own platform, then checks that every image arrived. `k3d image import` is not used: it imports every platform an image lists, Docker Desktop's containerd image store keeps only the local platform's layers of a pulled image, and the import fails while k3d reports success. Every container uses `imagePullPolicy: Never`, so a missing image fails at once instead of being pulled from somewhere else.
- **The same names and settings.** Each service keeps its Compose name and port, so every address is the same in both profiles. Settings that are not secret are in the ConfigMap `agentsentinel-settings`. Secrets are in the Secret `agentsentinel`, built by `k8s/cluster.py` from `.env` and passed to kubectl on standard input with a server-side apply, so the values are never in a file, a command line or an annotation. Each container gets only the keys it needs, and database addresses are built in the manifest from the password, as Compose builds them. Tests compare every workload's image, command and settings with `docker-compose.yml`.
- **PostgreSQL in the cluster.** A StatefulSet with a 1 GiB volume. The three setup steps are Jobs that wait for it, as `depends_on` does in Compose, and `cluster.py` runs them afresh on every `up`, since each is safe to run again.
- **Copies.** The gateway runs one copy with the `Recreate` strategy until US-23b.1, so two gateways never run at once. The demo bank runs one copy. The risk engine keeps no state and runs two, so one answers while the other is replaced. The rest run one each.
- **Resources and hardening.** Every container has CPU and memory requests and limits. Each service is limited to 512 MiB, the size of a Render free instance, so a service that fits here fits there. The application pods meet the restricted Pod Security Standard, as Compose's hardening does: a user other than root, a read-only filesystem with `/tmp` writable, no privilege escalation, every capability dropped, the runtime's default seccomp profile, no service account token and no service environment variables. The namespace enforces the baseline standard, which PostgreSQL meets as it runs in Compose.
- **One way in.** Only the dashboard is reachable from outside, through Traefik's Ingress on 127.0.0.1:8080. The Kubernetes API listens on 127.0.0.1:6550. Every other service is reachable only inside the cluster, or with `kubectl port-forward`.
- **One script.** `k8s/cluster.py` (Python standard library, like `tools/dev/make_env.py`) has `up`, `scenarios` and `down`, and runs the same on Windows, macOS and Linux. Every kubectl command it runs names the context `k3d-agentsentinel` and the namespace `agentsentinel`, so it never changes another cluster.
- **Checked in CI.** CI renders both folders with kustomize 5.8.1, the version built into kubectl 1.36, and checks every resource with kubeconform 0.8.0 against the Kubernetes 1.35 schemas, rejecting unknown fields. Both downloads are checked against their published SHA-256 sums.
- **Built on next.** Probes (US-23a.2), NetworkPolicy (US-23a.3), the autoscaler and rolling updates (US-23b) are added to `k8s/base`.

## Alternatives considered

| Alternative | Outcome |
|---|---|
| kind | Rejected. The plan names k3d (US-23a.4), and k3s brings Ingress, volumes and NetworkPolicy enforcement with it. |
| Helm | Rejected in Sprint 3 planning. The profile needs no templating, and Kustomize is built into kubectl. |
| The Kubernetes built into Docker Desktop | Rejected. It is one machine's setting, tied to Docker Desktop's version, and cannot be created and deleted per run. |
| Pulling the images from GitHub Container Registry | Rejected. CI pushes only main's images, tagged by commit, so a branch could not be tried before it merges, and a private package needs a login. The `images` setting of Kustomize can point at the registry later without changing a manifest. |
| A Secret file in the repository, encrypted | Rejected. It needs another tool and key, and `.env` is already the one place secrets live, for Compose too. |
| PostgreSQL outside the cluster | Rejected. The profile would need a database set up by hand. |
| NodePort for the dashboard | Rejected. The architecture names Ingress as the entry point, and k3s already runs Traefik. |

## Consequences

What we gain:

- One set of images, names and settings for Compose and Kubernetes, held together by tests (NFR-10).
- A cluster anyone with Docker Desktop, k3d and kubectl can create and delete with one command.
- Manifest mistakes fail CI before they reach a cluster.
- The base that probes, NetworkPolicy, the autoscaler and rolling updates build on.

What it costs:

- The first `up` builds and loads about ten images, which takes several minutes and several gigabytes.
- The evidence for self-healing, bypass, scaling and rollout comes from a local cluster, which the report must say (ADR-006).
- Until US-23b.1 the gateway has one copy, and replacing it leaves a short gap.
- A change to `.env` needs a new cluster, because the database keeps the passwords it was first given, as with `docker compose down -v`.
