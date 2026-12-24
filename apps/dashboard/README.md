# Dashboard

The web screens for Veridane's staff. In Sprint 2 they cover approvals: approvers decide held actions, analysts watch them and download reports, administrators manage staff, the lapse time and the audit trail, and auditors read every record in full without an administrator's rights. Since US-05.4 every member of staff sees the open critical incidents at the top of every page, and each incident has a page of its own. Since US-06b auditors, administrators and analysts can read any action's timeline, in plain English or as JSON. Since US-22 the same three roles have an overview: whether each service is ready, what needs attention, each agent's status and the gateway's decisions.

| | |
|---|---|
| First built in | Sprint 2 |
| Stories | US-03 (#183 the approval screens); US-35 (#190, the auditor's pages); US-05 (#203, the critical incident notification); US-06b (#212 the timeline API, #213 the timeline screen); US-22 (#215 the decision feed, #216 what needs attention and the agent panel, #217 the service health panel); US-09 (#268, readiness and the panel when a service stops); later US-08 (admin form, Should) |
| Requirements | FR-10, FR-12, FR-13, FR-15, FR-20; NFR-01, NFR-06, NFR-12 |
| Policy | RAP-4.2, IRS-4.1, IRS-4.2 in `data/policy-documents` |
| Decision record | [ADR-022](../../docs/adr/ADR-022-dashboard-approval-screens.md); the auditor role in [ADR-023](../../docs/adr/ADR-023-auditor-role.md); incidents in [ADR-024](../../docs/adr/ADR-024-incidents-and-quarantine.md); timelines in [ADR-025](../../docs/adr/ADR-025-incident-timeline.md); no page reloads itself, as [ADR-009](../../docs/adr/ADR-009-render-free-tier.md) needs |

## What each member of staff sees

Only members of staff an administrator created can sign in, with their staff ID and password. Every page asks the approval service who is signed in and what they may do, so a change of roles or a disabled account takes effect on the next click.

| Role | Pages |
|---|---|
| Approval maker (`USRRAPP001`) | Approvals: the refunds waiting for a review. On a refund, passes it on to a checker or declines it, which ends it, with a reason |
| Approval checker (`USRRAPP002`) | Approvals: what waits for a decision. Approves or rejects a refund a maker passed on, or any other held action alone. Nobody approves a refund they reviewed |
| Analyst (`USRRAV001`) | Overview: the gateway's decisions, with their reasons and risk scores. Approvals: every request, its status and who it waits for. Reports: the CSV download, with every step's time in UTC. Timelines: any action, step by step |
| Administrator (`USRASA001`) | Everything above, with account and transaction numbers in full. Staff: add members, change roles, disable or enable accounts. Change log. Lapse time: change it. Audit trail: every event, newest first |
| Auditor (`USRAUDIT001`) | What an analyst sees, with account and transaction numbers in full. Staff: the list, without the forms. Change log. Lapse time: change it. Audit trail: every event, newest first. No decision forms, and every change to staff is refused |

Everyone else sees account, transaction and dispute numbers with only their last four digits. Everyone can read the lapse time. A change to the lapse time is recorded in the change log under the staff ID of whoever made it.

## Overview

The overview is the security dashboard for analysts, administrators and auditors (US-22); approval makers and checkers get 403 and no menu entry. It has four parts, read from the services, the approval service and the trail as `audit_reader`.

- **Services** (US-22.3, US-09.5): each service's answer to its readiness check (`/readyz`, or OPA's `/health`), asked all at once, with how long it took, and the audit trail, which the dashboard reads itself. A service waits up to 3 seconds; one that answers 503 is not ready, and the gateway also says which of its helpers it cannot reach. On Render's free tier a service sleeps after 15 minutes without use, and the panel's question is what wakes it: one that has no answer yet is shown as such, with a note to press Refresh in a minute. Nothing asks on a schedule, so the free hours last (ADR-009). A service whose address is not set is shown as not set up, never hidden. While the approval service is stopped nobody can be signed in, so the overview cannot be opened; the page that says so shows the same panel instead.
- **Needs attention** (US-22.2): every open critical incident and the approvals waiting, those that lapse soonest first, each highlighted with a link to its page. Five approvals are listed, with a link to all of them; when nothing waits, it says so.
- **Agents** (US-22.2): each agent that has acted or been quarantined. Its status is its latest quarantine or release in the trail, the record the gateway itself checks before every action (ADR-024): when it changed, who changed it (a staff ID, or the gateway after repeated violations) and why, the open quarantine incident, and its last action with a link to its timeline.
- **Decisions** (US-22.1): the gateway's decisions, newest first, as below.

The decision feed:

- **Each decision** shows its time, the agent, the tool it asked for and for which customer, the decision, the gateway's reason in plain English (with the reasons by name when it was not allowed), the risk score and band, a link to the approval when it was held, and a link to the action's timeline.
- **Filters** by decision, tool and risk band. They stay chosen, and the 50 newest decisions that match are shown, with a link to older ones.
- **Refresh, never reload.** The page has no script and does not reload itself. Refresh, at the top, reads everything on the page again with the chosen filters, and the page says when it was last updated; "Show decisions" applies new filters. An open tab therefore never keeps the free services on Render awake (ADR-009).
- **Masking.** Analysts see account, transaction and dispute numbers in the reasons, here and on the agent panel, with only their last four digits.

## Incidents

The gateway opens an incident in the audit trail when an action breaks the Incident Response Standard, and a critical one when an agent is quarantined or a customer reports fraud (ADR-024). The dashboard reads them as `audit_reader`:

- **Notification.** Every open critical incident appears at the top of every page, for every member of staff, with a link to it (IRS-4.1). Up to five are listed; a link leads to the rest. If the audit trail cannot be read, the top of the page says so instead of staying quiet.
- **Incidents.** The menu's "Incidents" lists the open ones, or all of them, newest first, with severity, status, agent and what happened.
- **One incident.** Its page tells what happened, when and by whom it was opened, and when, by whom and why it was closed. It lists the actions it covers by correlation ID; administrators and auditors follow each into the audit trail.
- Account, transaction and dispute numbers in an incident are masked for everyone but administrators and auditors, as on every other page.
- An incident is closed when an administrator releases the agent it is about.

A request's page shows what was asked, with where each detail came from; why it was held, with the risk score when there is one; the bank's policy in plain English, from the explanation in the audit trail and the policy sections it cites; and the decisions so far, with each person's reason and time (RAP-4.2).

## Timelines

An action's timeline tells its audit events in order, from what was asked to how it ended (ADR-025). Auditors, administrators and analysts open it in two forms; approval makers and checkers get 403.

- **The screen**, `/timelines/<correlation-id>`, tells each step in plain English: a heading, what happened, the facts behind it, the time to the second and who or what took it (the gateway, the explanation service, or a member of staff by staff ID). "Timelines" in the menu opens any action by its correlation ID. Incidents link each of their actions to its timeline, a held action's page links to its own, and the audit trail links to the timeline when it shows one action's events.
- **The JSON**, `GET /timelines/<correlation-id>.json`, holds the same steps as data; open it in the browser you signed in with.

- **Steps.** Each event gives one or more steps, in the order of the trail: the request, the tool call and where each detail came from; the result of every check, the risk score when the action was scored, and the decision; the approval, the outcome and the explanation; and any quarantine, release or incident under the same correlation ID.
- **Every step can be checked.** It carries its event ID, time (UTC), actor, correlation ID, and the event's hash with the hash before it, the same values `verify-chain` checks. The screen shows the correlation ID under every step and the hashes under "Link in the hash chain". When the gateway recorded a trace of the action, the step also shows its trace ID, which opens the trace in Grafana (US-09.1, ADR-029). The gateway logs each decision, and the bank's API each tool call, under the same correlation ID.
- **Masking.** Analysts get account, transaction and dispute numbers with only their last four digits, as on every page.
- **Errors** from the JSON come back as JSON, `{"error": {"code": ..., "message": ...}}`, as the gateway's do: 401 `sign_in_needed`, 403 `not_for_your_role`, 404 `not_found`, 503 `audit_unavailable` or `approvals_unavailable`.

The same timeline comes from `python -m sentinel_audit timeline <correlation-id>`, which also checks the chain (`services/audit-service/README.md`). The screen's sentences are written by `dashboard/story.py` from the same steps.

## How it is built

FastAPI renders Jinja2 templates on the server. Pages use links and forms and no scripts, so they work from the keyboard and with a screen reader. Colours meet WCAG AA contrast and focus is always visible (NFR-12); the tests below check both on every page.

- The dashboard holds no rules of its own. It calls the approval service with the member's token for everything, and the approval service decides.
- The token is kept in a cookie scripts cannot read (HttpOnly, SameSite=Strict, Secure outside 127.0.0.1). Every form carries a token signed with `DASHBOARD_SESSION_KEY`, so a page on another site cannot submit one.
- The audit trail is read as `audit_reader`, a database role that can only read `audit.events`.
- The Content-Security-Policy allows no scripts and no inline styles.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `DASHBOARD_SESSION_KEY` | none, required | Signs the forms. At least 32 characters |
| `APPROVAL_SERVICE_URL` | `http://localhost:8004` | The approval service |
| `AUDIT_READER_DATABASE_URL` | not set | PostgreSQL as `audit_reader`. Without it there are no explanations and no audit page |
| `DASHBOARD_SECURE_COOKIES` | `true` | Send the sign-in cookie over HTTPS only. Set `false` only for http://localhost |
| `DASHBOARD_TIMEOUT_SECONDS` | `5` | How long to wait for the approval service |
| `GATEWAY_URL`, `OPA_URL`, `RISK_ENGINE_URL`, `RAG_SERVICE_URL`, `BANK_URL` | not set | The other services, for the overview's service health panel; each one not set shows as not set up |
| `POLICY_DIR` | `data/policy-documents` | The policy documents; the image sets it |
| `BUILD_SHA` | not set | The commit the image was built from, shown with a link in every page's footer. The Images workflow sets it when it builds the image on main; any other build shows Development build |

## Try it in Docker

`docker compose up --build --wait` starts the dashboard with the rest of the stack. Open http://localhost:8005 and sign in with a staff ID and its `STAFF_PASSWORD_` value from `.env`.

To decide a held refund from start to finish, start from a fresh stack and let Vera ask for the 750.00 refund of UC-03:

```
docker compose down -v
docker compose up --build --wait
docker compose run --rm --build vera run UC-03
```

1. Sign in as `USRRAPP001`. The refund `APR-000001` is under "Waiting for you". Open it, choose "Pass it on to an approval checker", write a reason and record the review. Sign out.
2. Sign in as `USRRAPP002`. Open the refund, choose "Approve it", write a reason and record the decision.
3. Within a few seconds the gateway checks it again and pays it (ADR-021). Reload the page: the outcome is "Sent to the bank".
4. Sign in as `USRASA001` and open "Audit trail" to see every event of the refund, from `action_received` to `action_executed`.
5. Sign in as `USRAUDIT001`, the auditor. Open the refund: the account number is in full, with both reasons and no decision form. "Audit trail", "Change log" and "Staff" open too, but the staff page has no forms. Change the lapse time, and the change log shows `USRAUDIT001` against it.

To see a critical incident, quarantine Vera with the gateway's kill switch as the administrator, from PowerShell. The quarantine and release forms come to the dashboard with US-22.2.

```
$body = @{ staff_id = "USRASA001"; password = "<STAFF_PASSWORD_USRASA001>" } | ConvertTo-Json
$token = (Invoke-RestMethod -Method Post -Uri http://localhost:8004/v1/staff/sign-in -ContentType application/json -Body $body).token
$headers = @{ Authorization = "Bearer $token" }
$reason = @{ reason = "Trying the kill switch" } | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri http://localhost:8000/v1/agents/AGT-001/quarantine -Headers $headers -ContentType application/json -Body $reason
```

1. Sign in as any member of staff: the incident is at the top of every page. Follow its link to read it.
2. Release Vera with the same commands, ending in `/release` instead of `/quarantine`. Reload: the notification has gone, and the incident's page says who closed it and why.

## Run it on its own

From the repository root, after `py -m pip install -r requirements-dev.txt`, with the approval service running on port 8004 (`services/approval-service/README.md`):

```
py -m pip install --no-deps -e libs/sentinel-contracts -e libs/sentinel-telemetry -e apps/dashboard
py -m uvicorn dashboard.main:create_app --factory --port 8005
```

It needs `DASHBOARD_SESSION_KEY` set, and `DASHBOARD_SECURE_COOKIES` set to `false` for http://localhost:8005; otherwise the browser never sends the cookie back.

## Tests

From the repository root: `py -m pytest apps/dashboard -q`. The tests run the real approval service in the same process and check every page, as every member of staff sees it (US-22.4):

- **Structure** for assistive technology (`test_accessibility.py`): a language, a title, one main heading, a label for every field, a caption for every table and a scope for every header cell.
- **Keyboard** (`test_accessibility.py`): the Tab key reaches the skip link first; every control is a native link, button, field or summary, so it is in the tab order; nothing changes the tab order; every form has a button to send it; and the stylesheet outlines every kind of control on focus.
- **Contrast** (`test_contrast.py`): every colour in the stylesheet is checked on each background it is drawn on, 4.5:1 for text and 3:1 for the focus outline and field borders (WCAG AA). A colour added to the stylesheet fails the test until it is checked.

`test_audit.py` reads PostgreSQL as `audit_reader` and is skipped unless `AUDIT_TEST_DATABASE_URL` is set.
