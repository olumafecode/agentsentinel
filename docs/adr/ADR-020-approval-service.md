# ADR-020: The approval service: staff accounts, the two-step decision, lapsing, and how the gateway collects outcomes

| | |
|---|---|
| Status | Accepted |
| Date | 2026-12-01 |
| Deciders | Product Owner, Scrum Master, Code Owners |
| Requirements | FR-10, FR-11, FR-13; NFR-01, NFR-06, NFR-08, NFR-12 |
| Stories | US-03 (#180 approval service; #181 and #182 the gateway's side; #183 and #184 the screens and acceptance tests) |

## Context

The gateway already decides HUMAN_REVIEW for a refund above 200.00 USD (RAP-3.3) and for an action the risk model rates as unusual (ADR-018). Until now nothing could hold such an action, so the gateway blocked it with `DEPENDENCY_UNAVAILABLE`. US-03 needs a place where a held action waits, people who may decide it, and a way for the outcome to reach the gateway so it pays or stops the action under the same correlation ID.

The Product Owner and the Scrum Master settled what the bank wants on 30 November 2026:

- A held refund is decided in two steps by two different people. An approval maker reviews it and either declines it, which ends it, or passes it on; an approval checker then approves or rejects it. Each writes down the reason. Any other action held for its score is decided by a checker alone (RAP-4.1, AAP-6.1).
- Four roles: approval maker (`USRRAPP001`), approval checker (`USRRAPP002`), analyst (`USRRAV001`), who watches and downloads reports, and administrator (`USRASA001`), who manages staff and the lapse time and sees every detail. Staff IDs replace the earlier `USR-0001` format in the synthetic schema.
- Only staff an administrator created can sign in, with a staff ID and a password.
- A held action lapses after 24 hours in production and 1 hour in the demonstration, and an administrator can change the time (RAP-4.4).
- When an approved refund is paid, the gateway checks it again; if something changed while it was held, it is stopped and recorded, not paid (RAP-4.3).

Three constraints shape the design. The public deployment runs on Render's free tier, where free web services have no private network between them and sleep when idle, so a call between two services must carry its own credentials and nothing may depend on a background job running on time. ADR-014 makes the gateway the only writer of the audit chain. And everything stays synthetic (NFR-08).

## Decision

- **Its own service, schema and role.** `services/approval-service` is a FastAPI service on port 8004. It keeps its records in PostgreSQL in the `approvals` schema: `staff`, `requests`, `settings` and `admin_changes`. Its role, `approval_service`, may read, add and update rows but delete none. Triggers make sure, for every role including the owner, that a request is never deleted, the held call never changes, and a recorded step, a settled status or an outcome never changes again; `admin_changes` is append-only. The migrator follows the audit store's pattern. `python -m approval_service setup` migrates and then seeds the four members of staff; in Docker Compose the one-shot `approval-setup` runs it. Without `APPROVAL_DATABASE_URL` the same rules run on an in-memory store, which the tests use.
- **Two callers, two credentials.** The gateway sends `APPROVAL_SERVICE_KEY` in `X-Service-Key`; the service compares SHA-256 digests in constant time. Members of staff sign in and get a token, `st1.<payload>.<signature>`, signed with `STAFF_TOKEN_KEY` by the same primitives as the execution and session tokens (ADR-010, ADR-012), with its own version prefix so no other token is accepted as one. A token names the member of staff and lasts eight hours. It carries no roles: they are read from the store on every call, so a role change or a disabled account takes effect at once. Signing out, or being disabled, ends every token issued until then.
- **Staff accounts.** Passwords are at least 12 characters and are stored only as salted scrypt hashes from Python's standard library (n = 2^14, r = 8, p = 1, a 16-byte salt). A wrong staff ID and a wrong password get the same answer, and an unknown staff ID still costs one scrypt check, so neither the answer nor its timing tells which IDs exist. Five wrong passwords in a row lock the account for 15 minutes (429 with `Retry-After`). A disabled account is refused only after the right password, so only its owner learns it is disabled. The four seeded staff get their first passwords from `.env` (`STAFF_PASSWORD_<staff ID>`); seeding never changes anyone who already exists. An administrator creates staff, changes their roles and disables or enables them, but never their own account, and every change goes into `admin_changes` in the same transaction.
- **What each role may do.**

  | | Approval maker | Approval checker | Analyst | Administrator |
  |---|---|---|---|---|
  | See requests, who each waits for, and the lapse time | Yes | Yes | Yes | Yes |
  | Review a held refund | Yes | | | |
  | Approve or reject | | Yes | | |
  | Download the CSV report | | | Yes | Yes |
  | Account, transaction and dispute numbers in full | | | | Yes |
  | Manage staff, set the lapse time, read the change log | | | | Yes |

  Everyone else sees the last four digits of those numbers, wherever they appear in the held call, the reason or a comment. One person may hold several roles.
- **The decision.** A held refund starts as `pending_review` and anything else as `pending_approval`. A maker's `proceed` moves a refund to `pending_approval` and `decline` makes it `rejected`; a checker's `approve` or `reject` makes it `approved` or `rejected`. Each step needs a reason of 3 to 500 characters. A checker who reviewed the same refund as its maker is refused (403 `same_person`) and is never listed among those it waits for. Each step is saved only while the request still has the status the person saw, so two people acting at once cannot both succeed; the second is told what happened.
- **Lapsing without a background job.** A request's expiry is fixed when it is held, from the lapse time then in force: 1 to 1,440 minutes, by default `APPROVAL_LAPSE_MINUTES` (24 hours; 60 minutes in Docker Compose) until an administrator sets another, which is kept and wins from then on. Every read and every step first marks the open requests whose time is up as `expired`, in one indexed update. A sleeping free instance therefore loses nothing: the first call after it wakes settles everything that lapsed meanwhile.
- **How the gateway uses it** (built in #181 and #182). The gateway sends each held action as a `HeldAction` to `POST /v1/held` and gets an `ApprovalTicket`; the same action sent again gets the same ticket, and another action under a used correlation ID is refused. The gateway collects settled requests from `GET /v1/held/settled`, oldest first, each with the call it holds, including those that lapsed. For each it checks the call again, pays it or stops it, writes `approval_decided` and then `action_executed` or `action_stopped` to the audit chain, and reports what it did to `POST /v1/held/{approval_id}/closure`. A request can be executed only if it was approved, and is closed only once. The gateway collects rather than being called back, because the approval service then never needs to reach the gateway, and a missed callback cannot leave an approved refund unpaid. The approval service never writes to the audit chain: the chain keeps one writer, and the approval service's own tables keep who decided what and when for the gateway to copy into `approval_decided`. The gateway's first decision on the action stays HUMAN_REVIEW, as ADR-018 requires.
- **Reports.** Analysts and administrators download every matching request as CSV, oldest first, with every step and its time in UTC, filtered by status, kind and creation day. A cell a spreadsheet would read as a formula gets a leading apostrophe.
- **One error form.** Every refusal is `{"error": {"code", "message"}}`, as in the other services. A body over 64 KB is refused before it is read, and a database that does not answer gives 503 `store_unavailable`.

## Alternatives considered

| Alternative | Outcome |
|---|---|
| Keep approvals inside the gateway | Rejected. Staff sign-in and screens would sit in the service every agent call goes through, and the gateway would hold state it does not need to decide. |
| One approver for every held action | Rejected by the Product Owner. A refund needs two people (RAP-4.1). |
| An identity provider such as Keycloak, with OpenID Connect | Rejected for now. It is one more service in 512 MB on the free tier, for four demonstration accounts. The tokens reuse signing code already reviewed, and the service can trust another issuer later without changing its rules. |
| bcrypt or Argon2 from a package | Rejected. scrypt in the standard library is also memory-hard and adds no dependency. |
| A scheduled job that expires requests | Rejected. A free instance sleeps, so the job would not run on time; expiring on every read is exact whenever anyone looks. |
| The approval service writes `approval_decided` itself | Rejected. The audit chain would get a second writer and a second database role, and the gateway already writes every other event for the action. |
| The approval service calls the gateway back | Rejected. The approval service would need the gateway's address and a credential for it, and a lost call would leave a decided request waiting. |

## Consequences

What we gain:

- Separation of duties holds in the code and in the database: two different people decide a refund, a recorded step cannot be rewritten, and nothing is ever deleted.
- A role change or a disabled account takes effect on the next call, and every administrator's change is logged.
- The gateway can retry every call safely, and an outage of the approval service only delays outcomes; while it is down, the gateway blocks new held actions with `DEPENDENCY_UNAVAILABLE`, as it does today.
- The same rules run in memory for tests and on PostgreSQL in the stack.

What it costs:

- There is no password reset or self-service password change yet. A member of staff who forgets their password needs an administrator to disable the old account and create a new one.
- A staff token is a bearer token: anyone who holds it acts as that person until it expires or they sign out. The screens (#183) must keep it out of URLs and logs.
- Anyone who knows a staff ID can lock that account for 15 minutes by typing wrong passwords. That is acceptable for a demonstration bank with four accounts.
- Collecting outcomes adds up to one collection interval between a decision and the payment.
- Signing out ends the person's tokens on every device, not only the one they signed out on.
- Staff IDs changed the synthetic schema to version 1.1.0. The labelled dataset (US-21) is unaffected: its row format has not changed since 1.0.0 (`ROW_FORMAT_VERSION` in `data/synthetic/dataset/files.py`), so it stays frozen and the risk model needs no retraining.
