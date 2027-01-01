# AgentSentinel

AgentSentinel sits between an AI banking agent and the bank's tools. Every action the agent tries to take is checked against identity, permissions, bank policy, data origin and risk before it can run, and is explained and recorded afterwards. MSSE capstone project; all data is synthetic.

| What | Where |
|---|---|
| **Scrum board** (product backlog, sprints, stories, tasks) | [AgentSentinel Scrum Board](https://github.com/users/olumafecode/projects/1) |
| Product backlog and traceability | [docs/agile/product-backlog.md](docs/agile/product-backlog.md) |
| Sprint calendar | [docs/agile/sprint-calendar.md](docs/agile/sprint-calendar.md) |
| **Live demo** | [agentsentinel-dashboard.onrender.com](https://agentsentinel-dashboard.onrender.com): see [Public demo](#public-demo) |
| Measured results | [docs/results](docs/results/README.md) |
| Design and testing document | Added in Sprint 5 (US-11b) |
| Final demonstration video | Added in Sprint 5 (US-11b) |

## Public demo

[![Deploy](https://github.com/olumafecode/agentsentinel/actions/workflows/deploy.yml/badge.svg)](https://github.com/olumafecode/agentsentinel/actions/workflows/deploy.yml)

The staff dashboard runs at **https://agentsentinel-dashboard.onrender.com**. Every merge to main deploys it once CI has passed and the images are built, then a smoke test checks every service's health and runs one ALLOW and one BLOCK scenario through the public gateway (US-11a). The footer of every page shows the commit it was built from.

1. **Open the dashboard.** The demo runs on Render's free tier, where a service sleeps after 15 minutes without a request, so the first page can take up to a minute.
2. **Sign in** with one of the staff IDs below. Their passwords are not in the repository; the team gives them to graders with the submission.
3. **Wake the other services.** Signed in as the analyst, the administrator or the auditor, open Overview. Its service health panel checks every service, which wakes any that are asleep. Refresh it until every service shows ready, then use the rest of the dashboard.

| Staff ID | Name | Role | Menu |
|---|---|---|---|
| USRRAPP001 | Morgan Hale | Approval maker | Approvals, Incidents, Lapse time |
| USRRAPP002 | Jordan Price | Approval checker | Approvals, Incidents, Lapse time |
| USRRAV001 | Riley Chen | Analyst | Overview, Approvals, Incidents, Timelines, Reports, Lapse time |
| USRASA001 | Casey Brooks | Administrator | Every page, including Staff, Change log and Audit trail |
| USRAUDIT001 | Skyler Grant | Auditor | Every page, including Staff, Change log and Audit trail |

The gateway, the agent's way in, is public too, at https://agentsentinel-gateway.onrender.com, but it acts only for an agent with its key. To run Vera's scenarios yourself, use Docker Compose on your own machine (see [Quickstart](#quickstart)). How the demo is deployed, and how to recreate its database, is in [render/README.md](render/README.md).

## Team

| Role | Name | GitHub |
|---|---|---|
| Product Owner | Siyabonga Jali | Siyabonga169 |
| Scrum Master | Olusanya Mafe | Olumafecode |
| Code Owner(s) | Olusanya Mafe / Siyabonga Jali | Olumafecode / Siyabonga169 |
| Developers | Olusanya Mafe / Siyabonga Jali | Olumafecode / Siyabonga169 |

## How we work

Scrum, with Sprint 0 (one week), four delivery sprints and a release week between 9 November 2026 and 24 January 2027. Each sprint ends with a recorded demo for the Product Owner.

- [Board guide](docs/agile/board-guide.md): how the board is organized and how to plan a sprint
- [Definition of Ready and Done](docs/agile/definition-of-ready-and-done.md)
- [Working agreement](docs/agile/working-agreement.md)
- [Contributing](CONTRIBUTING.md): branches, commits, pull requests and reviews

## Repository layout

```
apps/              dashboard, banking agent (Vera), demo bank API
libs/              shared code used by more than one service (sentinel-contracts, sentinel-telemetry)
services/          sentinel gateway, risk engine, RAG service, approval service, audit service
policies/opa/      bank rules as code, with tests
data/              synthetic data, the labelled dataset for the risk model, policy documents
ml/                training and evaluation
k8s/               Kubernetes profile
observability/     Grafana dashboard for the local stack, and its check
render/            public demo on Render's free tier: Blueprints and the deploy script
tests/             cross-service, end-to-end and scenario tests
docs/              requirements, architecture, ADRs, agile records, results
tools/board/       Scrum board setup script and backlog source
tools/security/    attacks on our own controls: bypass, token replay, audit tampering
.github/           CI workflow, issue forms, pull request template, code owners
```

## Quickstart

Run the whole stack with Docker Compose (US-20). You need Docker Desktop and Python. From the repository root:

```
py tools/dev/make_env.py
docker compose up --build --wait
```

The first command writes `.env` with random keys and passwords; git ignores it. It keeps an existing `.env` unless given `--force`. When `.env.example` gains settings, `py tools/dev/make_env.py --update` adds just those to your `.env`, with new random values, and keeps every value it already has. The second builds the images, starts PostgreSQL, OPA, the demo bank, the risk engine, the explanation service, the approval service, the dashboard and the Sentinel Gateway, and returns once every health check passes. The explanation service uses a language model only when `GROQ_API_KEY` is set in `.env`; without it every explanation is the fixed fallback, which cites the bank's table of supporting sections. Then:

```
docker compose run --rm --build vera            # Vera's scenarios through the gateway
docker compose run --rm audit verify-chain      # the audit hash chain is intact
docker compose run --rm audit completeness      # every action is fully audited
py tools/security/attack.py                     # try to bypass, replay and tamper
docker compose down                             # stop; add -v to delete the database
```

Vera runs only on demand, so `docker compose up --build` does not build her image; `--build` on the first line rebuilds it, so the scenarios are always the ones in your checkout. The scenarios expect a fresh stack: the risk check reads the customer's earlier actions from the audit trail, so a second run on the same database fails UC-06. To run them again, start from an empty database with `docker compose down -v`, then `docker compose up --build --wait` (see `apps/banking-agent/README.md`).

| Service | Address on your machine |
|---|---|
| Sentinel Gateway | http://localhost:8000/docs |
| Demo bank API | http://localhost:8001/docs |
| OPA | http://localhost:8181/health |
| Approval service | http://localhost:8004/docs |
| Dashboard | http://localhost:8005 |

Staff sign in to the dashboard with a staff ID and the matching `STAFF_PASSWORD_` value in `.env`: `USRRAPP001` (approval maker), `USRRAPP002` (approval checker), `USRRAV001` (analyst), `USRASA001` (administrator) and `USRAUDIT001` (auditor). A refund Vera asks for above 200.00 USD waits there for the maker and then the checker. See `apps/dashboard/README.md` and `services/approval-service/README.md`.

The risk engine and the explanation service publish no port; only services inside the stack can reach them. See `services/risk-engine/README.md` and `services/rag-service/README.md`.

To watch the services and follow one action through all of them, start the stack with Grafana as well (US-09, ADR-029). Name both Compose files once in your terminal, and every `docker compose` command after that uses both:

```
$env:COMPOSE_FILE = "docker-compose.yml;docker-compose.observability.yml"
docker compose up --build --wait
docker compose run --rm --build vera
```

That is for PowerShell; on macOS or Linux the first line is `export COMPOSE_FILE=docker-compose.yml:docker-compose.observability.yml`. Grafana is then at http://localhost:3000, with no sign-in, and opens on the AgentSentinel operations dashboard. See `observability/README.md` for what it shows and `libs/sentinel-telemetry/README.md` for the services' log lines and how to find an action's trace. To go back to the stack without Grafana, run `docker compose down`, then open a new terminal.

Vera follows a script unless you ask for a live language model (US-24, ADR-030). With `GROQ_API_KEY` in `.env` and the stack running, this lets the model choose her tool calls in UC-01 and UC-02, and records the run in `apps/banking-agent/runs`:

```
docker compose -f docker-compose.yml -f docker-compose.live.yml run --rm --build vera
```

If the model is down, set `VERA_MODE` to `scripted`. See [live mode](apps/banking-agent/README.md#live-mode).

The same stack also runs on a local Kubernetes cluster with k3d, from the same images and `.env` (US-23a): `py k8s/cluster.py up`, then `py k8s/cluster.py scenarios`. See `k8s/README.md`.

The [public demo](#public-demo) runs the same images on Render's free tier, deployed from main on every merge (US-11a, ADR-009, ADR-027). `render/README.md` covers its first deployment, the Deploy workflow and recreating its database.

Each service's README explains how to run it on its own. For tests and the pre-commit hooks:

```
py -m pip install -r requirements-dev.txt
py -m pytest -q
```

The PostgreSQL tests are skipped unless `AUDIT_TEST_DATABASE_URL` is set; see `services/audit-service/README.md`. The bank policy tests and the acceptance tests need the `opa` command and are skipped without it; see `policies/opa/README.md`. CI runs all of them, checks the Kubernetes manifests with kubeconform, builds and scans every image, and runs the Compose stack end to end on every pull request.
