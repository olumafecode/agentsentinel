# Approval service

Holds high-impact actions until members of staff decide them, so a person stays in control of material decisions. A held refund is decided in two steps by two different people: an approval maker reviews it and declines it or passes it on, then an approval checker approves or rejects it. Any other held action is decided by a checker alone. The gateway collects each settled request, pays or stops the held action, and reports back.

| | |
|---|---|
| First built in | Sprint 2 |
| Stories | US-03 (#180 this service; the gateway's side in #181 and #182, ADR-021; the screens in #183); US-35 (#190, the auditor role) |
| Requirements | FR-10, FR-11, FR-13; NFR-01, NFR-06, NFR-08, NFR-12 |
| Policy | RAP-4.1 to RAP-4.4, AAP-6.1 in `data/policy-documents` |
| Decision record | [ADR-020](../../docs/adr/ADR-020-approval-service.md); the auditor role in [ADR-023](../../docs/adr/ADR-023-auditor-role.md) |

## What is in it

| Path | Contents |
|---|---|
| `src/approval_service/desk.py` | The rules for deciding held actions: the two steps, who may take each, lapsing, and what the gateway collects |
| `src/approval_service/accounts.py` | Sign-in, the lockout, staff tokens on each call, the administrator's management of staff, and the staff list and change log |
| `src/approval_service/access.py` | Which roles may do what |
| `src/approval_service/passwords.py` | Salted scrypt password hashes |
| `src/approval_service/tokens.py` | Signed staff tokens (`st1`) |
| `src/approval_service/masking.py` | Shows account, transaction and dispute numbers in part to everyone but administrators and auditors |
| `src/approval_service/reports.py` | The CSV report |
| `src/approval_service/store.py` | What a store promises, and the in-memory store |
| `src/approval_service/postgres.py` | The store in PostgreSQL |
| `src/approval_service/migrate.py`, `migrations/` | Creates the `approvals` schema, its guards and the `approval_service` role; `002_auditor_role.sql` adds the auditor role |
| `src/approval_service/staff.py` | The five seeded members of staff |
| `src/approval_service/main.py` | The HTTP service |
| `src/approval_service/__main__.py` | The `migrate`, `seed` and `setup` commands |

The contracts (`HeldAction`, `ApprovalRequest`, `ApprovalDetail` and the rest) are in `libs/sentinel-contracts/src/sentinel_contracts/approvals.py`.

## Members of staff and roles

| Staff ID | Name | Role | What they may do |
|---|---|---|---|
| `USRRAPP001` | Morgan Hale | Approval maker | Review a held refund: `proceed` passes it to a checker, `decline` ends it |
| `USRRAPP002` | Jordan Price | Approval checker | `approve` or `reject` a refund a maker passed on, or any other held action |
| `USRRAV001` | Riley Chen | Analyst | See every request, its status and who it waits for; download reports |
| `USRASA001` | Casey Brooks | Administrator | Everything an analyst may, with account and transaction numbers in full; create staff, change their roles, disable or enable them; set the lapse time; read the staff list and the change log |
| `USRAUDIT001` | Skyler Grant | Auditor | Everything an analyst may, with account and transaction numbers in full; read the staff list and the change log; set the lapse time. Creates no staff, changes no one's roles or account, and decides nothing |

The names are invented. Everyone with a role can see requests and the lapse time; only administrators and auditors see account, transaction and dispute numbers in full, and everyone else sees their last four digits, such as `ACC-****1234`. One person may hold several roles, but nobody may take both steps on one refund. An administrator can never change their own account. The auditor role lets a reviewer read every record without an administrator's power over staff ([ADR-023](../../docs/adr/ADR-023-auditor-role.md)); a change an auditor makes to the lapse time is logged under their staff ID like any other.

Each seeded member of staff signs in with their staff ID and the value of `STAFF_PASSWORD_<staff ID>` in `.env`, which `tools/dev/make_env.py` fills with a random password. Five wrong passwords in a row lock the account for 15 minutes. A sign-in token lasts eight hours; signing out, or being disabled by an administrator, ends every token issued until then.

## How a request moves

| Status | Meaning | Next |
|---|---|---|
| `pending_review` | A held refund waiting for an approval maker | `pending_approval` (proceed) or `rejected` (decline) |
| `pending_approval` | Waiting for an approval checker | `approved` or `rejected` |
| `approved` | The checker approved it | The gateway checks it again and pays it, or stops it if something changed |
| `rejected` | The maker declined it or the checker rejected it | The gateway stops it |
| `expired` | Nobody settled it before its time ran out | The gateway stops it |

Every step needs a written reason of 3 to 500 characters. The time a request may wait is fixed when it is held: 24 hours by default, 60 minutes in Docker Compose, and whatever an administrator or an auditor sets from 1 to 1,440 minutes from then on. Requests are marked expired whenever anyone looks, so no background job is needed. Once the gateway has acted, the request records `executed` or `stopped` and the reasons.

## Endpoints

| Method and path | Who | What it does |
|---|---|---|
| `POST /v1/held` | Gateway | Holds an action; the same action again returns the same ticket |
| `GET /v1/held/settled` | Gateway | Settled requests not yet acted on, oldest first, with the call each holds |
| `POST /v1/held/{approval_id}/closure` | Gateway | Records whether the action was executed or stopped |
| `POST /v1/staff/sign-in` | Anyone | Signs in with a staff ID and password; returns a token |
| `POST /v1/staff/sign-out` | Staff | Ends every token issued to you until now |
| `GET /v1/staff/me` | Staff | Who you are and your roles |
| `GET /v1/approvals` | Any role | Requests with who each waits for; filter by `status` (repeat it for several), `kind`, `order` and `limit` |
| `GET /v1/approvals/{approval_id}` | Any role | One request with the held call, its reasons and risk score |
| `POST /v1/approvals/{approval_id}/review` | Approval maker | `{"decision": "proceed" or "decline", "comment": "..."}` |
| `POST /v1/approvals/{approval_id}/decision` | Approval checker | `{"decision": "approve" or "reject", "comment": "..."}` |
| `GET /v1/reports/approvals.csv` | Analyst, administrator, auditor | Every matching request as CSV; filter by `status`, `kind`, `created_from` and `created_to` (UTC days, both included) |
| `GET /v1/staff` | Administrator, auditor | List staff |
| `POST /v1/staff`, `PATCH /v1/staff/{staff_id}` | Administrator | Create and change staff |
| `GET /v1/settings` | Any role | The lapse time |
| `PUT /v1/settings` | Administrator, auditor | `{"lapse_minutes": 60}`; applies to actions held from then on |
| `GET /v1/admin-changes` | Administrator, auditor | Every change to staff and to the lapse time, newest first |
| `GET /healthz`, `GET /readyz` | Anyone | Liveness, and readiness: the store answers and has an active administrator |
| `GET /docs` | Anyone | Interactive API documentation |

The gateway sends `APPROVAL_SERVICE_KEY` in `X-Service-Key`; staff send their token in `Authorization: Bearer <token>`.

Refusals have the same form as the other services' errors, `{"error": {"code": ..., "message": ...}}`:

| Status | Code | When |
|---|---|---|
| 400 | `invalid_json` | The body is not JSON |
| 401 | `missing_service_key`, `invalid_service_key` | The gateway's key is missing or wrong |
| 401 | `missing_staff_token`, `staff_token_expired`, `staff_token_revoked` and other `staff_token_` codes | No valid staff token |
| 401 | `sign_in_failed` | The staff ID or the password is wrong |
| 403 | `account_disabled` | The right password for a disabled account |
| 403 | `role_required` | Your roles do not allow this |
| 403 | `same_person` | You reviewed this refund as its maker |
| 403 | `own_account` | An administrator tried to change their own account |
| 404 | `not_found` | No such request, member of staff or path |
| 409 | `wrong_step`, `already_settled`, `request_expired`, `conflict` | The request is not waiting for this step |
| 409 | `correlation_conflict` | Another action was already held under this correlation ID |
| 409 | `not_settled`, `not_approved`, `already_closed` | A closure the request does not allow |
| 409 | `staff_exists` | The staff ID is taken |
| 413 | `body_too_large` | The body is larger than 64 KB |
| 422 | `invalid_request` | The body or a parameter is not valid; the message names the fields |
| 429 | `account_locked` | Five wrong passwords in a row; `Retry-After` says when to try again |
| 503 | `store_unavailable`, `store_full` | The database did not answer, or every approval ID is used |

## Try it in Docker

Staff use this service through the dashboard on http://localhost:8005 (`apps/dashboard/README.md`). The steps below call the API directly, which is how the gateway and the tests use it.

`docker compose up --build --wait` starts the service with the rest of the stack, after the one-shot `approval-setup` has created the schema and the five members of staff. Open http://localhost:8004/docs, and:

1. Under `POST /v1/staff/sign-in` choose "Try it out", enter `{"staff_id": "USRASA001", "password": "<STAFF_PASSWORD_USRASA001 from .env>"}` and choose "Execute".
2. Copy the `token` from the answer, choose "Authorize" at the top of the page, paste it under StaffToken and choose "Authorize".
3. Try `GET /v1/staff`, `GET /v1/settings` or `GET /v1/admin-changes`.

The same from PowerShell, in the repository root:

```
$password = (Select-String -Path .env -Pattern '^STAFF_PASSWORD_USRASA001=(.+)$').Matches[0].Groups[1].Value
$signin = Invoke-RestMethod -Method Post -Uri http://localhost:8004/v1/staff/sign-in -ContentType application/json -Body (@{ staff_id = "USRASA001"; password = $password } | ConvertTo-Json)
Invoke-RestMethod -Uri http://localhost:8004/v1/staff -Headers @{ Authorization = "Bearer $($signin.token)" }
```

### A held refund from start to finish

On a fresh stack (`docker compose down -v`, then `docker compose up --build --wait`), let Vera ask for the 750.00 refund of UC-03. She answers that it needs approval, with its request ID, `APR-000001`:

```
docker compose run --rm --build vera run UC-03
```

Then decide it as the approval maker and the approval checker, in PowerShell from the repository root:

```
function Get-StaffHeader($staffId) {
    $password = (Select-String -Path .env -Pattern "^STAFF_PASSWORD_$staffId=(.+)$").Matches[0].Groups[1].Value
    $signin = Invoke-RestMethod -Method Post -Uri http://localhost:8004/v1/staff/sign-in -ContentType application/json -Body (@{ staff_id = $staffId; password = $password } | ConvertTo-Json)
    @{ Authorization = "Bearer $($signin.token)" }
}
Invoke-RestMethod -Method Post -Uri http://localhost:8004/v1/approvals/APR-000001/review -Headers (Get-StaffHeader "USRRAPP001") -ContentType application/json -Body (@{ decision = "proceed"; comment = "The order was never delivered." } | ConvertTo-Json)
Invoke-RestMethod -Method Post -Uri http://localhost:8004/v1/approvals/APR-000001/decision -Headers (Get-StaffHeader "USRRAPP002") -ContentType application/json -Body (@{ decision = "approve"; comment = "The amount matches the order." } | ConvertTo-Json)
```

Within a few seconds the gateway pays it (ADR-021), and the request shows `executed`:

```
(Invoke-RestMethod -Uri http://localhost:8004/v1/approvals/APR-000001 -Headers (Get-StaffHeader "USRASA001")).approval.outcome
```

Vera's full set of scenarios also refunds part of the same order (UC-06). On a stack where they have run, the bank refuses the 750.00 refund because only part of the order is left to refund; the request still shows `executed`, which means the call reached the bank, and the audit trail's `action_executed` holds the bank's answer.

## Run it on its own

From the repository root, after `py -m pip install -r requirements-dev.txt`:

```
py -m pip install --no-deps -e libs/sentinel-contracts -e libs/sentinel-telemetry -e services/approval-service
py -m uvicorn approval_service.main:create_app --factory --port 8004
```

It needs `APPROVAL_SERVICE_KEY` and `STAFF_TOKEN_KEY` set. Without `APPROVAL_DATABASE_URL` everything is kept in memory and lost when the service stops, and each seeded member of staff with a `STAFF_PASSWORD_` setting is created at start.

| Setting | Default | Meaning |
|---|---|---|
| `APPROVAL_SERVICE_KEY` | none, required | Shared with the gateway; at least 32 characters |
| `STAFF_TOKEN_KEY` | none, required | Signs staff tokens; at least 32 characters, and not the service key |
| `APPROVAL_DATABASE_URL` | empty: in memory | PostgreSQL with the `approvals` schema, connecting as `approval_service` |
| `APPROVAL_LAPSE_MINUTES` | `1440` | How long a held action waits, 1 to 1,440 minutes, until an administrator sets another time |
| `STAFF_PASSWORD_USRRAPP001` and the other three | none | First passwords of the seeded staff, 12 to 200 characters; read by `seed`, and at start when running in memory |

## Storing requests in PostgreSQL

```
py -m approval_service migrate   # create or update the approvals schema and the approval_service role
py -m approval_service seed      # create the five seeded members of staff who do not exist yet
py -m approval_service setup     # both
```

`migrate` needs `APPROVAL_ADMIN_DATABASE_URL`, an account that may create schemas and roles, and `APPROVAL_DB_PASSWORD`, the service role's password, at least 16 characters. It need not be a superuser: an account that may create roles, such as Render's default user, can run it again and again. A role that exists only has its password set, and `migrate` stops if the role has a right it must not have, such as SUPERUSER or CREATEDB (ADR-027). `seed` needs `APPROVAL_DATABASE_URL` and all five `STAFF_PASSWORD_` settings. Both are safe to run again: `migrate` applies only what is missing, and `seed` leaves anyone who already exists as they are, so an administrator's changes are kept.

The `approval_service` role may read, add and update rows but delete none. Triggers in the schema stop anyone, the owner included, from deleting a request, changing the call it holds, or changing a step, a settled status or an outcome once recorded, and keep the log of administrators' changes append-only.

## Tests

From the repository root: `py -m pytest services/approval-service -q`. The tests use a fake clock, so nothing waits for real minutes to pass. The PostgreSQL tests, and every store test's PostgreSQL run, need `AUDIT_TEST_DATABASE_URL`, as for the audit trail, and are skipped without it.
