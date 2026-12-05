# ADR-009: Public hosting on Render's free tier

| | |
|---|---|
| Status | Accepted |
| Date | 2026-12-05 |
| Deciders | Product Owner, Scrum Master, Code Owners |
| Requirements | NFR-04, NFR-10, NFR-14 |
| Stories | US-11a, US-11b |

## Context

ADR-006 put the public demo on a container hosting platform, deployed from main, and left the choice between Railway and Render to Sprint 3. The capstone handbook asks for a web application deployed to a free-tier production host by submission on 24 January 2027. Grading can take up to four weeks after that, so the demo has to keep working until about 21 February 2027 without a paid plan.

The demo has seven web services: the gateway, OPA, the risk engine, the explanation service, the approval service, the demo bank and the dashboard. They share one PostgreSQL database with pgvector, which three one-off setup jobs prepare in Docker Compose: the audit setup, the approval setup and the explanation service's setup, which also stores the policy corpus. Vera is a command-line agent, not a service.

Render's free tier sets the constraints:

- A free web service sleeps after 15 minutes without traffic and takes up to a minute to wake. A workspace gets 750 free instance hours a month, and every free service is suspended once they run out.
- A free web service cannot receive private network traffic, and private services have no free type, so every service has a public address.
- Each free service has 512 MB of memory and 0.1 CPU, and free services cannot run one-off jobs.
- A free Render Postgres database expires 30 days after it is created, and a workspace can have only one at a time. After it expires there are 14 days to upgrade it before it is deleted. Render Postgres supports pgvector.

The Sprint 3 refinement on 3 December 2026 chose Render's free tier with no paid services, and changed US-11a's second criterion from private networking to service keys.

## Decision

- **Render's free tier, with no paid services.** Seven free web services and one free Render Postgres database, in one region.
- **The same images as everywhere else.** Each service runs the image the Images workflow pushes to ghcr.io from main, tagged with the commit, as a Render image-backed service. The public demo, Docker Compose and Kubernetes therefore run the same images (ADR-006, NFR-10). Render holds a registry credential to pull them while the packages are private.
- **Configuration in the repository.** A Render Blueprint (`render.yaml`) declares the services, their health check paths, the database and which settings are secret. Secret values are entered in Render and never committed.
- **Every internal service checks a key.** Every free service is public, so a call between services must prove who made it, as ADR-017, ADR-019 and ADR-020 anticipated:
  - Already in place: the gateway needs the agent's key, the bank needs a single-use token from the gateway for every call (ADR-010), the approval service needs its service key or a staff token, and the dashboard needs a sign-in.
  - Added in US-11a: OPA checks a bearer token, and the risk engine and the explanation service check a service key that only the gateway holds. The explanation service matters most, because it holds the language model provider's key.
  - Network isolation itself is shown only in the Kubernetes profile (US-23a), as ADR-006 already said.
- **The database setup runs from the deployment job.** Free services cannot run one-off jobs, so the CD job in GitHub Actions runs the three setup images against the database's external URL. The database's default user and the passwords the setup needs (each role's database password and the staff passwords) are GitHub secrets. The services keep connecting as their own limited roles, `sentinel_gateway`, `audit_reader`, `approval_service` and `rag_service`, exactly as in Docker Compose. Render's default user is not a superuser but can create users; the first deployment confirms it can create these roles before anything else is built on it.
- **The final database is created on 23 January 2027.** It then lasts until about 22 February, past the four weeks of grading. The database used while building in Sprint 3 is deleted first, because only one free database can exist. Everything in it is synthetic and comes back from the setup (ADR-008): the policy corpus, the staff accounts and an empty audit trail. Recreating it is a step-by-step guide in the README: create the database, put its URLs into Render and GitHub, and run the CD job. If grading runs past the expiry, the database is upgraded during its 14-day grace period.
- **Built for services that sleep.** Nothing pings the services on a schedule and no page reloads itself (ADR-022, US-22), so the free hours last. The dashboard's service health panel wakes every service, and the README tells graders to open it first and wait until each one shows ready. The CD smoke test wakes each service the same way before its ALLOW and BLOCK checks. A request that reaches the gateway before OPA or the risk engine is awake is blocked, because the gateway fails closed; the same request works once they are awake.
- **HTTPS throughout.** Render serves every service over HTTPS on its onrender.com address, so the dashboard keeps its Secure cookies (ADR-022).
- **Deployed from main.** After the Images workflow pushes a commit's images, the CD job runs the database setup, tells Render to deploy those images and runs the smoke test against the public URLs (US-11a).

## Alternatives considered

| Alternative | Outcome |
|---|---|
| Railway | Rejected. Its free plan includes private networking between services, which would have kept criterion 2 as first written, but it gives $1 of resource usage a month. Seven services and a database through four weeks of grading would very likely use more, and the demo would stop when the credit ran out. Its $5 trial lasts only 30 days. |
| Render private services and a paid database | Rejected. Private services start at $7 a month each, so the five internal services alone would cost $35 a month, and the handbook asks for a free tier. Kept only as the fallback for the database, during its grace period. |
| Render building each image from the repository | Rejected. Nine images would build on Render's free build time, and the public demo would no longer run the same images as Docker Compose and Kubernetes. |
| All services in one container | Rejected. It would turn seven services into one, but its image would differ from the other two profiles, one fault would stop everything, and 512 MB would have to hold them all. |
| Each service running its own setup at start | Rejected. Every service would need the database's default user, which can create roles and change any table, instead of its own limited role. |

## Consequences

What we gain:

- A public URL at no cost, deployed from main, running the same images as the other two profiles.
- No service on the internet answers a call that does not carry its key or token.
- A database that outlives grading, as long as it is recreated on 23 January.

What it costs:

- The first request after a quiet spell waits up to a minute for each sleeping service, and is blocked if OPA or the risk engine is still asleep. Graders are told to wake the services first.
- Every service has a public address, so protection rests on keys, not the network. A leaked key exposes its service until the key is rotated.
- The database's external URL is reachable for the CD job, so its default user's password is its protection; it is kept only as a GitHub secret. The threat model update in US-11a covers this.
- The database must be recreated before submission, and nothing in it survives that. Running out of the 750 free hours would suspend every service until the next month.
- Memory and wake-up times are measured on the first deployment, the explanation service's in particular (ADR-019).
- If Render's default user cannot create the four roles, this decision is revisited before the deployment goes further.

## Sources

Checked on 5 December 2026:

- Render free tier: https://render.com/docs/free
- Render prebuilt images: https://render.com/docs/deploy-an-image
- Render Postgres extensions: https://render.com/docs/postgresql-extensions
- Render Postgres users: https://render.com/docs/postgresql-credentials
- Render pricing: https://render.com/pricing
- Railway plans: https://docs.railway.com/pricing/plans
