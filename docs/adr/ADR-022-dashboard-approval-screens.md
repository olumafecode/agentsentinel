# ADR-022: The dashboard: server-rendered pages, the sign-in cookie, and reading the audit trail

| | |
|---|---|
| Status | Accepted |
| Date | 2026-12-01 |
| Deciders | Product Owner, Scrum Master, Code Owners |
| Requirements | FR-10, FR-12, FR-15; NFR-01, NFR-09, NFR-12 |
| Stories | US-03 (#183 the approval screens) |

## Context

ADR-020 put every rule about staff in the approval service: who may sign in, what each role may see and do, the maker and checker steps, masking and the lapse time. Staff still needed screens. RAP-4.2 says an approver sees the request, the amount, the reason, the risk score and the part of the policy that applies, in plain English, and the checker also sees the maker's decision. IRS-4.2 says held refunds are shown to approvers on the dashboard. Analysts watch requests and download reports; administrators manage staff and the lapse time and read the whole audit trail.

Three questions had to be settled:

- What the dashboard is built with. The architecture left "React or server-rendered UI" open. The team writes Python, the deadline is 24 January 2027, and production runs on Render's free tier.
- Where a member of staff's sign-in is kept in the browser, and how a page on another site is stopped from submitting a form in their name.
- How the dashboard reads the audit trail. The policy explanation of a held action (ADR-019) and the trail an administrator inspects are in `audit.events`, which so far only the gateway could reach.

## Decision

- **Server-rendered pages, no scripts.** The dashboard is a FastAPI app in `apps/dashboard` that renders Jinja2 templates on the server and serves one style sheet. Pages use plain links and forms, so every control works from the keyboard and with a screen reader, and nothing needs a build step. It runs on port 8005.
- **The dashboard holds no rules.** It calls the approval service with the signed-in member of staff's token for everything: who they are, the queue, the request, each step, the report, staff and the lapse time. It hides what a role cannot use, but the approval service decides and refuses. It asks who the member is on every page, so a role change or a disabled account takes effect on the next click.
- **The token stays in a cookie scripts cannot read.** After sign-in the staff token goes in the `agentsentinel_staff` cookie with HttpOnly, SameSite=Strict and Path=/, for as long as the token lasts (8 hours). Secure is on unless `DASHBOARD_SECURE_COOKIES` is false, which the Compose stack sets because it serves plain HTTP on 127.0.0.1. Signing out revokes the token in the approval service and deletes the cookie.
- **Every form carries a token.** A signed-in member's forms carry HMAC-SHA256(`DASHBOARD_SESSION_KEY`, "form:" + staff token), checked with a constant-time comparison. The sign-in form, used before there is a token, carries a random value that is also kept in a short-lived cookie, and the two must match. A form without the right token is refused, and so is one larger than 16 KB.
- **Headers on every response.** A Content-Security-Policy of `default-src 'none'; style-src 'self'; img-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'`, so no script and no inline style can run; `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer` and `Cache-Control: no-store`, so pages with customer details are not cached.
- **The audit trail through a read-only role.** Migration 003 adds `audit_reader`, which may only `SELECT` from `audit.events`: no other table, no insert, update or delete, and no migration table. The audit setup gives it a password from `AUDIT_READER_DB_PASSWORD`; without one the role cannot sign in. The dashboard connects as `audit_reader` through `AUDIT_READER_DATABASE_URL`. Approvers see only one thing from the trail: the explanation recorded for the request, masked like the rest of the page for everyone but administrators. Administrators see every event, newest first, filtered by correlation ID or event type, 50 to a page. Without the setting the dashboard still works, without explanations or the audit page.
- **The policy text comes from the documents.** The dashboard reads `data/policy-documents` the way the explanation service does, and shows the sections the explanation cited, or, until there is one, the sections the README's table gives for the request's reasons.
- **Readiness.** `/readyz` is ready when the approval service answers. It reports the audit trail as ready, unavailable or not configured, without depending on it.

## Alternatives considered

| Alternative | Outcome |
|---|---|
| A React single-page app | Rejected. It needs a Node toolchain, a build in CI and in each image, and a way to keep the token from scripts that a server-rendered page does not need. The screens are forms and tables, which HTML does well. |
| Pages calling the approval service from the browser | Rejected. The browser would hold the token where scripts can read it, and the approval service would need CORS and to be reachable from the internet. |
| A signed session of the dashboard's own, holding the staff ID | Rejected. It would be a second sign-in to keep in step with the approval service, and revoking the token there would not end it. |
| Reading the trail as `sentinel_gateway` | Rejected. That role can add events, so a bug or a stolen password in the dashboard could add to the trail. A role that can only read keeps the gateway the trail's only writer. |
| An HTTP API in the audit service for the trail | Kept for later. US-06b's incident timeline may need one; until then a read-only role is less code and gives the same protection. |
| Playwright tests in a browser | Not needed now. With no scripts, the HTML the server returns is what the browser shows, so the tests drive the app through a test client against the real approval service and check each page's structure: language, title, one main heading, labels, table captions and header scopes. |

## Consequences

What we gain:

- Approvers see everything RAP-4.2 lists on one page, and the maker and checker steps cannot be taken by anyone the approval service would refuse.
- Nothing in the browser can read the staff token, and a page on another site cannot submit a form for a signed-in member of staff.
- The dashboard can read the audit trail but never change it.

What it costs:

- Every page asks the approval service who is signed in, which adds one call per click.
- Plain HTTP with `DASHBOARD_SECURE_COOKIES=false` is only for 127.0.0.1. A public deployment (US-11a) must serve HTTPS and leave the setting at its default.
- A page does not update itself; staff reload it to see a request settled.
- Staff sign-in is a new trust boundary in front of the approval service, so the threat model is reviewed at the next sprint review.
- The README's table of reason codes and sections is now read by the dashboard as well as the explanation service, so its format must stay as it is.
