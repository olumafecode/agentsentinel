# ADR-027: Render Blueprints: the database first, keys made by Render, and the main tag

| | |
|---|---|
| Status | Accepted |
| Date | 2026-12-19 |
| Deciders | Product Owner, Scrum Master, Code Owners |
| Requirements | NFR-04, NFR-10, NFR-14 |
| Stories | US-11a (#38, task #228), US-11b |

## Context

ADR-009 put the public demo on Render's free tier: seven image-backed web services and one free PostgreSQL database, configured by a Render Blueprint, with the database setup run from outside Render and every internal call checked with a key. Building the first deployment (US-11a.3) found five facts that ADR-009 does not settle:

- A Blueprint asks for each secret it marks `sync: false` only when the Blueprint is created. Each service connects to the database as its own role, at the database's internal address, and that address exists only once the database does. ADR-009 also asks that the first deployment confirm Render's default user can create those roles before anything else is built on the database.
- Render's default user is not a superuser, and PostgreSQL lets only a superuser name the SUPERUSER attribute in `ALTER ROLE`. The setup commands ran `ALTER ROLE ... NOSUPERUSER NOCREATEDB NOCREATEROLE` for a role that already existed, so every setup after the first would have failed. Run against a local database owned by a user with Render's rights, the second run of the audit setup stopped with "permission denied to alter role".
- Render calls each service's health check every few seconds and restarts a service after 60 seconds of failures. The gateway's and the dashboard's readiness paths call other services.
- The Images workflow tags images only with their commit. A Blueprint names one image per service, and Render applies it again whenever the Blueprint changes.
- A service's onrender.com address is its name, unless another account already uses that name; then Render adds a random suffix.

## Decision

- **Two Blueprints, the database first.** `render/database.render.yaml` holds the free database: PostgreSQL 17, as in Compose, in Render's Ohio region in the United States, where the examiners are, open to every address so the setup can run from GitHub Actions and from a maintainer's machine. `render/services.render.yaml` holds the seven services in the same region. Each is created from the Render Dashboard with its own Blueprint Path, in that order, so each resource is managed by one Blueprint. This replaces the single `render.yaml` that ADR-009 names; everything else ADR-009 decides stands.
- **One script between them.** `render/deploy.py` checks that the default user can create roles and that pgvector is available, and stops before anything else if not. It then runs the three setup images against the database's external address with `sslmode=require`, and checks that each role logs in and has no right beyond its own tables. It prints the values the services' Blueprint asks for, and its `check` command wakes every service and checks that each is ready on the database and that every service but the dashboard and the gateway refuses a call without its key or token (US-11a criterion 2). Its settings come from `.env.render`, which git ignores, or from the environment, so the CD job (US-11a.4) runs the same commands with GitHub secrets.
- **Setup that a hosted database's own user can run again.** A new role is created with no rights beyond logging in, as before. For a role that exists, only its login and password change, and the setup then stops if the role has SUPERUSER, CREATEDB, CREATEROLE, REPLICATION or BYPASSRLS. This applies to Compose and Kubernetes as well, where it changes nothing for the roles the setup itself made. Tests run each setup twice as a user with Render's rights.
- **Keys made by Render.** Each key only services use is a `generateValue` setting on the service that checks it: OPA's token, the risk engine's, the explanation service's and the approval service's keys, the bank's execution token key, the staff token key and the dashboard's session key. The gateway copies the ones it sends with `fromService`. No person sees or stores them. The bank's reset key is left out, so its reset endpoint stays off on the public demo.
- **Secrets asked for once.** The services' Blueprint asks for seven values when it is created: each role's database address on the private network, Vera's key as `AGENT_KEYS`, the session token key, and an optional Groq key. `render/deploy.py secrets` prints them from `.env.render`. Vera's key, the session token key and the staff passwords stay in `.env.render`, since the smoke test and staff need them.
- **Addresses from Render.** Each address the gateway and the dashboard use is the other service's `RENDER_EXTERNAL_URL`, copied with `fromService`, so it is right even when Render adds a suffix. Free services cannot receive private network traffic, so these are the public HTTPS addresses.
- **Liveness health checks.** Render's health check for each service is its liveness path, `/healthz`, or `/health` for OPA, as the Kubernetes liveness probe is. Readiness is checked by the dashboard's service health panel and by `render/deploy.py check`.
- **The main tag.** On main, after the vulnerability scan, the Images workflow also tags each image `main`, unless main has moved on to a newer commit. The services' Blueprint names that tag, so whenever Render deploys on its own it runs the newest scanned images. The CD job will deploy each commit's own tag (US-11a.4).

## Alternatives considered

| Alternative | Outcome |
|---|---|
| One Blueprint with the database and the services | Rejected. The four database addresses would have to be typed before the database existed, then corrected in four services by hand, and those services would first start with no database. |
| The database created by hand, outside any Blueprint | Rejected. Its plan, version, region and allow list would be nowhere in the repository. |
| Every key typed into the Blueprint by a person | Rejected. Each shared key would be typed twice, and a person would hold keys only services need. |
| Each commit's tag written into the Blueprint | Rejected. Every deployment would need a commit to main, and a later change to the Blueprint would put an older tag back. |
| Readiness paths as Render's health checks | Rejected. The gateway's and the dashboard's call the other services every few seconds, which would keep all seven awake and use up the free hours, and a service would be restarted whenever one it depends on was asleep. |
| Each service's address written into the Blueprint | Rejected. An address is known only once Render has made the service. |

## Consequences

What we gain:

- Render's default user is checked before anything is built on the database, as ADR-009 asks, and the setup can run on every deployment.
- No secret in the repository, and the keys between services in no person's hands.
- A database address that the Blueprint form asks for once, already right.
- The same images, settings and checks as Compose and Kubernetes, held together by tests.

What it costs:

- Two Blueprints to create in order, with the setup between them. `render/README.md` lists the steps.
- `.env.render` holds the default user's address and every password on the machine that runs the setup. Git ignores it; the threat model update (US-11a.6) covers it.
- When Render adds a suffix to a name, `.env.render` needs that service's address for `check`; the services themselves follow it.
- The main tag moves. Which commit is running is shown by Render's deploy history and, from US-11a.5, the build SHA in the dashboard footer.
- The region cannot change once the database and services exist.
