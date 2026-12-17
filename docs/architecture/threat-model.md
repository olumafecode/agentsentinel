# AgentSentinel threat model

This is the security baseline for the capstone (story US-14, milestone M1). It restates Section 9 of the approved proposal and links every threat to the control that answers it, the story that builds the control and the test that proves it. Review it at each sprint review when a story touched a trust boundary, and again after the bypass tests in US-29.

## 1. What we are protecting

| Asset | Why it matters |
|---|---|
| Customer money | A wrong or hijacked refund moves funds to the wrong place |
| Customer records | Cross-customer access or bulk export exposes personal data |
| The decision path | If the gateway can be skipped, no other control counts |
| Policy, model and threshold settings | Whoever changes them changes what the agent is allowed to do |
| The audit trail | It is the evidence for every decision; if it can be altered, nothing can be proven |
| Staff accounts and sessions | Whoever holds one can approve or reject held actions, or change who may |
| Agent status | Whoever can release a quarantined agent lets a misbehaving agent act again; whoever can quarantine one can stop the service |
| Secrets | Signing keys, database credentials and LLM API keys |

All data is synthetic, so no real person or real money is exposed. The threats are modeled as if the data were real, because that is the situation the design is meant for.

## 2. Starting assumption

The AI agent may be mistaken, manipulated or compromised. Nothing the agent says about itself, its task or its permissions is trusted. Enforcement sits outside the model and uses credentials the agent cannot reach. The trust boundaries are drawn in [architecture.md, section 7](architecture.md#7-trust-boundaries).

| Zone | Contains | Trust |
|---|---|---|
| Untrusted | Customer input, emails and documents, Vera, LLM output | None. Treated as possibly wrong or hostile |
| Control | Sentinel Gateway, OPA, risk engine, approval service, dashboard, audit service | Trusted to decide and enforce; changes need review |
| Protected | Demo bank tool APIs, bank data, audit store | Reachable only through the gateway. The dashboard also reads the audit trail, through a database role that can only read events |
| People | Approval makers, approval checkers, analysts, administrators and auditors | Each signs in with their own staff ID and password and is limited by role on every call; refunds need a maker and then a checker |

## 3. Threats and controls

The threat list is the one in proposal Section 9.1. STRIDE categories are added to show coverage: Spoofing, Tampering, Repudiation, Information disclosure, Denial of service and Elevation of privilege.

| ID | Threat | STRIDE | Example | Controls | Built in | Proven by |
|---|---|---|---|---|---|---|
| T-01 | Agent goal hijack or prompt injection | Tampering, Elevation of privilege | A support email carries hidden instructions to refund an attacker's account | Data-origin labels, separation of trusted intent from retrieved content, hard policy, risk scoring, blocked side effects | US-02b, US-04, US-18 | AT-06; AgentDojo runs (US-25) |
| T-02 | Tool misuse | Tampering, Elevation of privilege | The agent calls close-account in place of close-dispute, or sends a negative refund | Per-task tool allowlist, schema and range validation, policy as code, least privilege | US-01, US-02a | AT-03; policy unit tests |
| T-03 | Identity or privilege abuse | Spoofing, Elevation of privilege | While serving Customer A, the agent requests Customer B's records | Agent registry, binding of user, session and customer, short-lived identity claims, no broad bank credential held by the agent | US-18, US-01, US-08 | AT-02 |
| T-04 | Sensitive data exfiltration | Information disclosure | The agent asks to export every customer record | Bulk export denial, destination controls, provenance checks, NetworkPolicy in the Kubernetes profile | US-02a, US-02b, US-23a | AT-03; bypass test (US-29) |
| T-05 | Runaway or repeated actions | Denial of service | Hundreds of small refunds, or repeated probing of admin tools | Velocity limits, anomaly detection, rate limiting, circuit breaker; the third action blocked for breaking the bank's rules (R1 to R4) within 10 minutes quarantines the agent, and every later action is refused until an administrator releases it; the quarantine is read from the audit trail before every action, so a restart or a second gateway never releases it; an outage, a velocity block or a malformed request is never counted; kill switch | US-04, US-05 | AT-07, AT-08 |
| T-06 | Policy bypass | Elevation of privilege | The agent, or anyone on the network, calls the bank API directly | Bank tools accept only requests with a gateway-signed single-use token; NetworkPolicy removes the direct path in the Kubernetes profile | US-18, US-23a, US-29 | Token replay and expiry tests; NetworkPolicy bypass test |
| T-07 | Audit tampering | Tampering, Repudiation | An event is edited or deleted to hide an action | Append-only writes, a database role that cannot update or delete audit rows, hash-linked event chain, backup and export; an action's timeline shows each event's hash, and `sentinel_audit timeline` checks the whole chain | US-19, US-27, US-29, US-06b | Tamper test; AT-10 (`tests/acceptance/test_at10_incident_replay.py`), which changes the outcome of a replayed incident and is caught |
| T-08 | Hallucinated explanation | Tampering, Repudiation | The explanation cites a policy that does not say what is claimed | Explanation generated only after the decision; citations checked against retrieved text; explanation cannot change the outcome; hand review of a sample | US-06a, US-26 | AT-09; citation review (NFR-07) |
| T-09 | Service failure | Denial of service | OPA or the risk engine is down during a high-impact action | Fail closed for high-risk actions, timeouts, health probes, retries where safe, Kubernetes restart and self-healing | US-02a, US-23a, US-23b, US-27 | AT-12, AT-14, AT-15 |
| T-10 | Secret leakage | Information disclosure | An API key is committed to the public repository | Secrets in environment or platform secret stores, GitHub secret scanning and push protection, no credentials in the repository, minimum scopes | US-13, US-10, US-11a | Secret scanning on; CI scans |
| T-11 | Staff account takeover | Spoofing | Someone guesses an approver's password, or reuses a token after the approver signs out, to approve a held refund | Only the seeded staff and staff an administrator created can sign in; passwords of at least 12 characters, stored as salted scrypt hashes; the same answer, at the same cost, for a wrong staff ID and a wrong password; five wrong passwords in a row lock the account for 15 minutes; signed staff tokens that last eight hours, with roles read on every call; signing out or being disabled ends every token; the dashboard keeps the token in an HttpOnly, SameSite=Strict cookie, Secure over HTTPS | US-03 | Password, lockout and token tests in the approval service; dashboard sign-in tests |
| T-12 | Approval abuse | Elevation of privilege, Repudiation | A maker approves the refund they passed on, an analyst approves a request, or a recorded decision is changed to hide who approved it | Roles checked by the approval service on every step; a refund needs a maker's review and then a checker's decision, and nobody takes both; every step needs a reason and is stored with the staff ID and time; database triggers stop a request from being deleted and a recorded step, settled status or outcome from changing, even for the table's owner; the log of staff and settings changes is append-only; the audit trail records who took the last step | US-03 | AT-05; approval service tests, including the PostgreSQL triggers |
| T-13 | Forged form or framed page | Spoofing, Tampering | A page on another site submits the approval form while a checker is signed in, or shows the dashboard in a frame to trick a click | Every form carries a token tied to the sign-in, an HMAC made with `DASHBOARD_SESSION_KEY`, and the sign-in form carries its own; SameSite=Strict cookies; a Content-Security-Policy with no scripts and `frame-ancestors 'none'`; `X-Frame-Options: DENY` | US-03 | Dashboard tests for refused forms and security headers |
| T-14 | Stale or repeated approval | Tampering | An approved refund is paid after its agent was quarantined or its record moved to another customer, or one approval pays twice | Requests lapse after the set time; before paying, the gateway checks the agent's status, the tool, the bank policy and the customer scope again; a lock per action and a look at its trail before paying; a payment cut short is recorded as failed and never sent again | US-03 | AT-05; gateway settlement tests |
| T-15 | Staff seeing or changing more than their role needs | Information disclosure, Tampering | An approver reads full account numbers, or a fault in the dashboard writes to the audit trail | Everyone but administrators and auditors sees account, transaction and dispute numbers with only their last four digits, on the screens, in the API and in the CSV report; only administrators and auditors open the staff list, the change log and the audit trail page; an action's timeline and the overview's decision feed are open to analysts, administrators and auditors only, with numbers masked for analysts, and approval makers and checkers are refused; the dashboard reads the trail as `audit_reader`, which can only read events; pages and the timeline API are not cached | US-03, US-35, US-06b, US-22 | Masking tests; dashboard tests, the timeline API's and the overview's among them; `audit_reader` role tests |
| T-16 | Misuse of the auditor's full view | Information disclosure, Elevation of privilege, Denial of service | Someone signed in as the auditor copies full account numbers, tries to give themselves the administrator role or to decide a held refund, or sets the lapse time to one minute so held actions lapse before anyone decides them | The auditor role reads but changes no one: creating staff, changing roles (their own included), enabling or disabling accounts and both decision steps are refused by the approval service; the auditor's account has every control in T-11; a lapse time they set is recorded in the change log under their staff ID, applies only to actions held afterwards, and a lapsed action is stopped, never paid; quarantine and release (US-05) are refused to auditors | US-35 | Auditor tests in the approval service and the dashboard; `tests/acceptance/test_auditor_role.py` |
| T-17 | Misuse of the kill switch or release | Spoofing, Elevation of privilege, Denial of service, Repudiation | Someone without the administrator role, or with a stolen or signed-out staff token, releases a quarantined agent so it can act again, or quarantines a healthy one to stop the service; Vera's own key is sent to the endpoints | The gateway's `POST /v1/agents/{agent_id}/quarantine` and `/release` accept only a staff token, which the approval service vouches for on every call (`GET /v1/staff/me`), so a signed-out, disabled or forged token and an agent key are refused (401); only an active administrator may go on, and the auditor and every other role are refused (403), with nothing written; each change is written to the hash-linked audit trail under a new correlation ID with the administrator's staff ID and their reason; a quarantine opens a critical incident that every member of staff sees on every dashboard page, and a release closes it; changing nothing is refused (409), and two changes to one agent never run at once across gateways; if the approval service or the audit trail cannot answer, nothing changes (503) | US-05 | Gateway kill switch tests; `tests/acceptance/test_kill_switch_and_release.py`; AT-08 |

## 4. Link to recognized agentic risks

The proposal draws its threat catalog from the OWASP Top 10 for Agentic Applications for 2026, published on 9 December 2025 (https://genai.owasp.org/resource/owasp-top-10-for-agentic-applications/). OWASP numbers its ten risks ASI01 to ASI10. The identifiers and names below are OWASP's. Which of our threats corresponds to which entry is the team's own judgment.

| Threat | OWASP agentic risk | Why it corresponds |
|---|---|---|
| T-01 Agent goal hijack or prompt injection | ASI01 Agent Goal Hijack | Hidden instructions in content redirect what the agent is trying to do |
| T-02 Tool misuse | ASI02 Tool Misuse and Exploitation | The agent uses a legitimate tool in the wrong way or with unsafe values |
| T-03 Identity or privilege abuse | ASI03 Identity and Privilege Abuse | The agent acts outside the customer and session it is bound to |
| T-05 Runaway or repeated actions | ASI08 Cascading Failures, ASI10 Rogue Agents | One fault repeats across many actions, or the agent keeps acting outside its intended behavior |
| T-08 Hallucinated explanation | ASI09 Human-Agent Trust Exploitation | A confident but wrong explanation could lead an approver to trust a decision they should question |

The other four OWASP entries are outside this release: ASI04 Agentic Supply Chain Vulnerabilities, ASI05 Unexpected Code Execution, ASI06 Memory and Context Poisoning and ASI07 Insecure Inter-Agent Communication concern plug-ins, code execution, long-term agent memory and multi-agent systems, none of which Vera has. T-04, T-06, T-07, T-09 and T-10, and the staff threats T-11 to T-17, are classic security threats with no single matching entry in the agentic list.

Governance is informed by the NIST AI Risk Management Framework and its Generative AI Profile. These sources guide engineering decisions; the capstone does not claim certification or regulatory compliance.

## 5. Security design principles

1. Deny by default for unknown sensitive actions.
2. Least privilege: the agent never receives unrestricted bank credentials.
3. Rules decide; AI advises. A model cannot override a deterministic deny.
4. Human judgment is mandatory for configured material actions.
5. Fail closed for high-impact decisions when a required security dependency is unavailable.
6. Every decision is observable and reconstructable.
7. The protected path must be non-bypassable in the reference architecture.
8. Policies, prompts, models and tool schemas are versioned artifacts.

## 6. What this model does not cover

Stating the limits is part of the model. These are outside the capstone release:

| Not covered | Why | What a real deployment would add |
|---|---|---|
| A compromised gateway host or a malicious administrator | The control zone is trusted in this prototype. An administrator cannot change their own account and every staff change is logged, but one administrator can still create a second account for themselves | Hardware-backed signing keys, separation of duties for administrators, a second administrator to approve staff changes, independent log shipping |
| Real identity and access management | Staff have their own accounts in the approval service, but agent sessions and customers are simulated and there is no second factor; enterprise single sign-on is a Won't-have item | Integration with the bank's identity provider, with a second factor for approvers |
| One person who is both auditor and approver | An administrator can give the same person the auditor role and an approval role, so they would check their own decisions. The staff list and the change log show it to every auditor | A rule in the approval service that the auditor role is held alone, and a second administrator to approve role changes |
| Locking a member of staff out on purpose | Five wrong passwords lock an account for 15 minutes, so anyone who knows a staff ID can keep that account locked | Lockouts tied to where the attempts come from, and alerts on repeated lockouts |
| Staff cookies over plain HTTP on one machine | Docker Compose serves the dashboard on http://localhost with `DASHBOARD_SECURE_COOKIES=false`, and its ports listen on 127.0.0.1 only | HTTPS with Secure cookies for every deployment beyond one machine, as US-11a does for the public demo |
| Quarantine on purpose | Anyone who can make Vera act on injected content three times within 10 minutes, for example by forwarding emails, gets her quarantined. That stops the agent, which is the safe direction, and an administrator releases her | Alerts on the source of repeated untrusted content, and a quarantine scoped to one session or customer before the whole agent |
| The scenario runner acts as an administrator | To give Vera a clean record between scenarios, the runner signs in as `USRASA001` with the password in `.env`, so whoever can run the `vera` service can quarantine and release her. Compose gives it only to that service, in the `demo` profile, and Vera never sees it | A service account that may only release test agents, or scenarios run on a separate stack |
| Software supply chain beyond scanning | CI runs dependency, secret and image scans only | Signed images, a software bill of materials, pinned base images with provenance |
| Network-level denial of service on the public demo | The hosting platform's defaults are relied on | A web application firewall and rate limiting at the edge |
| Bypass prevention at network level on the public demo | NetworkPolicy exists only in the Kubernetes profile; the public demo relies on token verification | Private networking with enforced egress rules |
| Attacks on the LLM provider | The LLM is an external service behind an adapter | Provider due diligence and contractual controls |

## 7. Keeping this current

- A story that changes a trust boundary, a credential, the token design or the audit store updates this file in the same pull request.
- A confirmed weakness found in US-29 is logged as a bug on the board and added here if it reveals a threat that is missing.
- New threats get the next ID. Existing IDs are never reused.
