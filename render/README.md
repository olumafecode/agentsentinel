# Public demo on Render

AgentSentinel's public demo on Render's free tier: the seven services Docker Compose runs, from the same images, and one free PostgreSQL database. Every service has a public HTTPS address, so every call between services carries a key or token, and the services reach the database over Render's private network.

| | |
|---|---|
| First built in | Sprint 3 |
| Stories | US-11a (#227 the service keys, #228 the first deployment, #229 deploying from main with a smoke test; #230 the live URL, the build in the dashboard's footer and the guide to recreating the database; #231 the threat model for the public site); US-11b (the final database on 23 January 2027) |
| Requirements | NFR-04, NFR-10, NFR-14 |
| Decision records | [ADR-009](../docs/adr/ADR-009-render-free-tier.md) (Render's free tier), [ADR-027](../docs/adr/ADR-027-render-blueprints.md) (these Blueprints) |
| Threats | [Threat model](../docs/architecture/threat-model.md): what each public address answers without a key or token, and T-18 to T-21 |

## What runs

| Render resource | From Compose | Blueprint | Health check |
|---|---|---|---|
| Database `agentsentinel-db`, PostgreSQL 17 | `postgres` | `database.render.yaml` | |
| Web service `agentsentinel-opa` | `opa` | `services.render.yaml` | `/health` |
| Web service `agentsentinel-demo-bank` | `demo-bank` | `services.render.yaml` | `/healthz` |
| Web service `agentsentinel-risk-engine` | `risk-engine` | `services.render.yaml` | `/healthz` |
| Web service `agentsentinel-rag-service` | `rag-service` | `services.render.yaml` | `/healthz` |
| Web service `agentsentinel-approval-service` | `approval-service` | `services.render.yaml` | `/healthz` |
| Web service `agentsentinel-gateway` | `gateway` | `services.render.yaml` | `/healthz` |
| Web service `agentsentinel-dashboard` | `dashboard` | `services.render.yaml` | `/healthz` |

Everything runs on the free plan in Render's Ohio region, in the United States, where the examiners are. The Blueprint names each service's image as `ghcr.io/olumafecode/agentsentinel/<image>:main`, which the Images workflow tags after its vulnerability scan on main; the Deploy workflow deploys each commit's own tag. Compose's three setup jobs run from `deploy.py` instead, because free services cannot run one-off jobs. Vera is not a service; the smoke test runs two of her scenarios against the public gateway.

Render's health check is each service's liveness path, the one the Kubernetes liveness probe uses. Render calls it every few seconds; the gateway's and the dashboard's readiness paths call other services, so they would keep every service awake and use up the 750 free hours a month. Readiness is checked by the dashboard's service health panel and by `py render/deploy.py check`.

## Settings

No setting value that is secret is in this folder. Each one comes from one of three places:

| Where it comes from | Settings |
|---|---|
| Made by Render (`generateValue`) on the service that checks it; the gateway copies the ones it sends (`fromService`) | `OPA_TOKEN`, `RISK_ENGINE_KEY`, `RAG_SERVICE_KEY`, `APPROVAL_SERVICE_KEY`, `EXECUTION_TOKEN_KEY`, `STAFF_TOKEN_KEY`, `DASHBOARD_SESSION_KEY` |
| Asked for once, when the services' Blueprint is created (`sync: false`); `py render/deploy.py secrets` prints each value | `AUDIT_DATABASE_URL`, `AUDIT_READER_DATABASE_URL`, `RAG_DATABASE_URL`, `APPROVAL_DATABASE_URL`, `AGENT_KEYS`, `SESSION_TOKEN_KEY`, `GROQ_API_KEY` (optional) |
| Another service's public address (`fromService`, `RENDER_EXTERNAL_URL`) | `BANK_URL`, `OPA_URL`, `RISK_ENGINE_URL`, `RAG_SERVICE_URL`, `APPROVAL_SERVICE_URL`, `GATEWAY_URL` |

The rest are the same values as in `docker-compose.yml`, plus `PORT`, which tells Render the port each image listens on. Two Compose settings are left out on purpose: `DEMO_ADMIN_KEY`, so the bank's reset endpoint stays off (the bank keeps its data in memory, so each restart returns it to its seeded state), and `DASHBOARD_SECURE_COOKIES`, which keeps its default, true, behind HTTPS.

`.env.render`, at the repository root, holds what the deployment needs from you: the database's two addresses, which you paste in, and the passwords and keys `py render/deploy.py env` makes. Git ignores it, as it ignores `.env`. Keep it; the database was set up with its passwords. When it does not exist, `deploy.py` reads every setting from the environment instead, which is how the Deploy workflow passes them from its GitHub environment. `py render/deploy.py env --update` adds any setting a newer `deploy.py` needs to an existing `.env.render`, and keeps every value it has.

## First deployment

You need Docker Desktop running, Python with `requirements-dev.txt` installed, a GitHub account with access to this repository, and a Render account. Run every command from the repository root. The order matters: the database is checked and set up before the services exist.

1. **Wait for the images.** After this folder is merged, the Images workflow on main pushes every image with its commit tag and the `main` tag. Wait until it has finished.
2. **Make a GitHub token.** In GitHub, Settings, Developer settings, Personal access tokens, Tokens (classic): generate a classic token with only the `read:packages` scope.
3. **Log Docker in to the registry**, with your GitHub username and the token as the password:
   ```
   docker login ghcr.io -u <your GitHub username>
   ```
4. **Give Render the same token.** In Render, Workspace Settings, Container Registry Credentials: add a credential with the name `ghcr-agentsentinel` exactly (the Blueprint names it), the registry GitHub, your GitHub username and the token.
5. **Create the database's Blueprint.** In Render: New, Blueprint, then Connect next to `olumafecode/agentsentinel` (if it is not listed, let Render's GitHub app see the repository first; Render reads the Blueprint files from it). Name it `agentsentinel-database`, branch `main`, Blueprint Path `render/database.render.yaml`. Deploy Blueprint, and wait until the database is available.
6. **Write `.env.render`**:
   ```
   py render/deploy.py env
   ```
   Open the database's page in Render, then Connect. Paste the Internal address into `RENDER_DATABASE_INTERNAL_URL` and the External address into `RENDER_DATABASE_EXTERNAL_URL`, each in full.
7. **Check and set up the database**:
   ```
   py render/deploy.py database
   ```
   It first shows what Render's default user may do. If it stops because that user cannot create roles, stop there: ADR-009 is revisited before anything else. Otherwise it runs the audit, explanation service and approval service setups, then checks that each of the four roles logs in and has no right beyond its own tables.
8. **Print the services' settings**:
   ```
   py render/deploy.py secrets
   ```
9. **Create the services' Blueprint.** In Render: New, Blueprint, Connect next to the same repository. Name it `agentsentinel-services`, branch `main`, Blueprint Path `render/services.render.yaml`. Render asks for the values step 8 printed: paste each into the field of the same name, and leave `GROQ_API_KEY` empty unless you have a Groq key. Deploy Blueprint, and wait until all seven services are live.
10. **Check each address.** Each service's page shows its address. If any is not `https://<its name>.onrender.com`, which happens when another account already uses that name, put it in `.env.render` under that service's `RENDER_..._URL` setting.
11. **Check the deployment**:
    ```
    py render/deploy.py check
    ```
    It wakes every service, then checks that each is ready on the database and that each service other than the dashboard and the gateway refuses a call without its key or token.
12. **Sign in.** Open the dashboard's address, sign in with a staff ID and its `STAFF_PASSWORD_` value from `.env.render`, and look at the service health panel.

## What `check` shows

| Service | Ready on the database | Refused without its key or token (US-11a criterion 2) |
|---|---|---|
| OPA | `/health?bundles=true` | A decision: 401 |
| Risk engine | `/readyz` | A score and its model card: 401 `missing_service_key` |
| Explanation service | `/readyz`, with `index` `pgvector` | An explanation: 401 `missing_service_key` |
| Approval service | `/readyz`, with `store` `postgres` | Holding an action and settled approvals: 401 `missing_service_key`; the approvals and staff lists: 401 |
| Demo bank | `/readyz` | A customer lookup, a refund and an ownership lookup: 403 `missing_token` |
| Gateway | `/readyz`, with the audit trail, OPA, the risk engine, the explanation service, the approval service and the demo bank ready | Open by design: it checks the agent's key on every action |
| Dashboard | `/readyz`, with the audit trail and the approval service ready | Open by design: staff sign in |

The explanation service, the approval service, the gateway and the dashboard connect at the database's internal address, so their readiness shows they reach it over Render's private network.

## Deploying from main

Every merge to main deploys the public demo (US-11a.4). The Deploy workflow, `.github/workflows/deploy.yml`, starts once the Images workflow has pushed a commit's images from main. It then runs, for that commit:

| Step | What it does |
|---|---|
| Wait for CI | Waits for the CI workflow on the same commit, and deploys nothing unless it passed |
| `py render/deploy.py database --tag <commit>` | The commit's own setup images against the database, as in the first deployment |
| `py render/deploy.py release --tag <commit>` | Asks Render to deploy the commit's image to each of the seven services, and waits until every deploy is live. Render keeps the running instance until the new one passes its health check, so the demo stays up |
| `py render/deploy.py smoke --tag <commit>` | The same checks as `check`: it wakes every service, timing each, checks each is ready on the database, and checks criterion 2's refusals. Then the commit's banking-agent image runs Vera's UC-01 (ALLOW) and UC-04 (BLOCK) through the public gateway, giving Vera a clean record first as every scenario run does |

UC-01 and UC-04 pass on a database that keeps every earlier run's actions: `tests/acceptance/test_smoke_scenarios.py` runs them twelve times on one audit trail. UC-06 is left out, because it expects a fresh trail. The smoke test's actions stay in the audit trail, as Vera's, with the administrator's releases that give her a clean record.

Deployments take turns, and a newer commit replaces an older one still waiting. GitHub lists each deployment under the repository's environment `public-demo`, with the dashboard's address. To deploy a commit again, open the Deploy workflow's run in the Actions tab and re-run it.

### Its settings

The workflow reads its settings from the GitHub environment `public-demo`, which only main may deploy from, so no workflow run for another branch can read its secrets. Each step gets only the settings its command needs.

| In `public-demo` | Settings |
|---|---|
| Secrets | `RENDER_API_KEY`, `RENDER_DATABASE_EXTERNAL_URL`, the four role passwords, the five staff passwords, `VERA_AGENT_KEY` and `SESSION_TOKEN_KEY` |
| Variables | Each service's ID on Render: `RENDER_GATEWAY_ID`, `RENDER_DASHBOARD_ID`, `RENDER_OPA_ID`, `RENDER_RISK_ENGINE_ID`, `RENDER_RAG_SERVICE_ID`, `RENDER_APPROVAL_SERVICE_ID`, `RENDER_BANK_ID`; and any `RENDER_..._URL` that `.env.render` gives |

`RENDER_API_KEY` is a Render API key with only the Deploys: Run permission. It can start, cancel and read deploys, and change nothing else on Render.

### Setting it up, once

Before the Deploy workflow first runs, put its settings in GitHub from `.env.render`. You need GitHub's command line, `gh`, signed in as an administrator of the repository.

1. **Make the Render API key.** In Render: Account Settings, API Keys, Create API key. Name it `agentsentinel-deploy`, choose the workspace that holds the AgentSentinel services, and give it only Deploys: Run. Generate it and copy it; Render shows it once.
2. **Add the new settings to `.env.render`**:
   ```
   py render/deploy.py env --update
   ```
3. **Fill them in.** Paste the key into `RENDER_API_KEY`. For each service, open its page in Render and copy the ID from the page's address, the part that starts `srv-`, into its `RENDER_..._ID` setting.
4. **Install and sign in to `gh`** (on Windows, in a new terminal after installing):
   ```
   winget install --id GitHub.cli -e
   gh auth login
   ```
5. **Put the settings in GitHub**:
   ```
   py render/deploy.py github
   ```
   It creates the environment `public-demo` open only to main, then sets the secrets, passing each to `gh` on standard input, and the variables.

`py render/deploy.py smoke` also runs from your machine, against the `main` images, and `py render/deploy.py release --tag <commit>` deploys a commit's images by hand.

## Recreating the database

A free database expires 30 days after Render creates it. From then on no service can reach it unless it is upgraded to a paid plan, and 14 days later Render deletes it with its data. Render emails as the expiry approaches. Recreating it starts a new 30 days with an empty database: the audit trail, incidents and approvals start again, and the staff get their passwords from `.env.render` again. The first one was created on 20 December 2026 and expires at about 00:46 Central time on 19 January 2027, so it is recreated on 18 January, and the final database is created on 23 January 2027 (US-11b).

Run every command from the repository root, in this order. The services keep running throughout, but cannot reach the database until step 6, so the dashboard shows no audit trail until then.

1. **Delete the old database.** In Render, open `agentsentinel-db`, scroll to the bottom of its Info page and click Delete Database. A workspace can have only one free database at a time, so the old one goes first.
2. **Create it again from its Blueprint.** Open the `agentsentinel-database` Blueprint and click Manual sync; if the button is not there, set Auto Sync to No on the Blueprint's Settings page first. Render creates `agentsentinel-db` again from `render/database.render.yaml`, with the same name, version and region. Wait until it is available.
3. **Put its new addresses in `.env.render`.** On the new database's page, click Connect at the top right. Paste the Internal address into `RENDER_DATABASE_INTERNAL_URL` and the External address into `RENDER_DATABASE_EXTERNAL_URL`. Change nothing else: step 4 gives the new database the roles and staff passwords already in `.env.render`.
4. **Check and set up the new database**:
   ```
   py render/deploy.py database
   ```
5. **Print the services' new database addresses**:
   ```
   py render/deploy.py secrets
   ```
6. **Give the four services their new addresses.** On each service's Environment page in Render, replace the setting's value with the one step 5 printed for it, and save with the option that redeploys. `AGENT_KEYS`, `SESSION_TOKEN_KEY` and `GROQ_API_KEY` have not changed; leave them as they are.

   | Service | Setting |
   |---|---|
   | `agentsentinel-gateway` | `AUDIT_DATABASE_URL` |
   | `agentsentinel-dashboard` | `AUDIT_READER_DATABASE_URL` |
   | `agentsentinel-rag-service` | `RAG_DATABASE_URL` |
   | `agentsentinel-approval-service` | `APPROVAL_DATABASE_URL` |

7. **Give the Deploy workflow the new external address**:
   ```
   py render/deploy.py github
   ```
8. **Check the deployment** once the four services show Deployed:
   ```
   py render/deploy.py check
   ```
9. **Run the smoke test from GitHub.** In the Actions tab, open the latest Deploy run and re-run it. It deploys the same commit again, then runs the smoke test against the new database.

## Later

- `py render/deploy.py database` is safe to run again: the setup changes only what is missing or out of date. The Deploy workflow runs it on every deployment, with `--tag` set to the commit.
- A change to either Blueprint on main is applied by Render. A setting asked for once (`sync: false`) is not asked for again; change it on the service's Environment page.
- A free database expires 30 days after it is created: [Recreating the database](#recreating-the-database) lists the steps and the two dates, 18 January and 23 January 2027.
- A service sleeps after 15 minutes without a request and takes up to a minute to wake. A call to the gateway before OPA and the risk engine are awake is blocked, because the gateway fails closed; open the dashboard's service health panel first.
