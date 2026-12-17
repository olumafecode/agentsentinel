# Sprint 3 weekly scrums and refinement

Sprint 3 runs 14 December 2026 to 3 January 2027. Record what was actually said and the real date of each meeting.

## Weekly scrum

**Date:** 16 December 2026  
**Attendees:** Olusanya Mafe / Siyabonga Jali  

| Person | Finished since the sprint started | Doing next | Blockers |
|---|---|---|---|
| Olusanya Mafe | Sprint 3 planning with task issues #200 to #231 (PR #232); ADR-024, incidents and quarantine recorded in the audit trail (PR #233); the incident record (US-06b.1, PR #236); quarantine after three blocked actions within ten minutes, the kill switch and release for administrators, and the scenario runner's reset (US-05.1 to US-05.3, PR #237); the critical incident notice on every dashboard page and the incident pages (US-05.4, PR #238); AT-08, UC-07 active and the threat model for the kill switch (US-05.5 and US-05.6, PR #239); ADR-025, the incident timeline (PR #240); the timeline API and the audit `timeline` command (US-06b.2, PR #241); the timeline screen in plain English (US-06b.3, PR #242); AT-10 with chain verification (US-06b.4, PR #243); the demo of US-05, US-06b and US-35 | US-22: the decision feed (US-22.1), then the agent panel with pending approvals and critical incidents highlighted (US-22.2), the service health panel (US-22.3) and the page tests (US-22.4); then US-23a | Resolved: the first quarantine commit failed the Docker Compose check, because every scenario runs on one stack and the blocks in UC-02 and UC-04 quarantined Vera before UC-06; fixed by having the scenario runner quarantine and release Vera before each scenario, so each starts with a clean record (PR #237). Resolved: a release failed with `invalid_staff_token` while preparing the demo, because staff tokens last eight hours; signing in again fixed it |
| Siyabonga Jali | Approved ADR-024 (PR #233) and ADR-025 (PR #240); watched the demo of the kill switch, the incident notice on every page and an incident's timeline as an auditor and as an analyst; accepted US-05 (#34), US-06b (#35) and US-35 (#190) with closing comments | Sprint 4 refinement on 17 December; accept US-22 once its panels are in | None |

Progress against the plan: 13 of the 31 points are accepted (US-05, US-06b and US-35). The US-06b timeline, planned for week 2, was finished in week 1. 18 points are left: US-22 (3), US-23a (5), US-11a (5) and US-23b (5). Nothing is deployed on Render yet (US-11a, week 3), so no free hours are used.

Decisions:

- The scenario runner quarantines and releases Vera before each scenario and releases her at the end of a run, signing in as the administrator USRASA001 (`APPROVAL_SERVICE_URL`, `SCENARIO_ADMIN_ID` and `SCENARIO_ADMIN_PASSWORD`; set all three or none). Running Vera while she is quarantined therefore releases her, so a demo runs the scenarios before using the kill switch.
- A release closes the agent's quarantine incidents only. High and medium incidents stay open in Sprint 3, as ADR-024 says; closing them after review is a later story.

Board updated during the meeting: Yes  
Actions (owner, due):

- Olusanya Mafe: finish US-22 (US-22.1 to US-22.4), by 20 December
- Olusanya Mafe: start US-23a once US-22 is in review, by the 23 December scrum
- Olusanya Mafe: save the US-05 and US-06b demo screenshots in `docs/agile/sprints/sprint-3/` for the review, by 3 January
- Both: refine the Sprint 4 stories (US-24, US-09, US-25, US-26, US-27, US-29) on 17 December



## Backlog refinement for Sprint 4

**Date:** 17 December 2026  
**Attendees:** Olusanya Mafe / Siyabonga Jali  

Sprint 4 runs 4 to 17 January 2027 and ends with the feature freeze. Its goal is milestones M5 and M6: security, utility, latency and resilience are measured against the targets.

Sprint 4 candidates checked against the Definition of Ready:

| Story | Points | Ready? | Notes or re-estimate |
|---|---|---|---|
| US-24 Run Vera with a live LLM through a provider adapter | 3 | Yes | Uses Groq through the same kind of adapter as the explanation service (US-06a), with the same `GROQ_API_KEY` in `.env`, so the live model costs nothing. The spend cap becomes a cap on model calls per run and a timeout; Groq's free limits are checked on the first day. Scripted mode stays the default, and one setting switches between them. The live model is the untrusted part the gateway already guards, so the trust boundaries do not change. US-25 depends on it, so it is built first |
| US-09 Expose health, latency, error and decision metrics | 5 | Yes, with one change | Criterion 3's health tile is the service health panel from US-22.3, so task 5 only adds readiness turning false when a dependency stops. Tracing, Prometheus metrics, the Grafana dashboard and JSON logs are new; the logs keep the correlation ID the services already write. Prometheus and Grafana run in Docker Compose only, not on Render, and are shown in the recorded demo for M5 |
| US-25 Measure protection with the AgentDojo banking suite | 8 | Yes, with one change | AgentDojo has its own banking tools, so routing them through the gateway means adding them to the tool registry and the OPA policy. Setup B (deterministic checks only) needs a gateway setting that skips the risk check without failing closed; the choice is recorded in an ADR. Starts with a one-day spike: install AgentDojo, route one task through the gateway, and check the model's free limits for a full run. If the spike shows 8 points is not enough, Setups B and C are cut to a stated subset of tasks rather than the sprint slipping. Depends on US-24 |
| US-26 Measure the scenario suite against the success targets | 5 | Yes | The frozen test split (US-21), AT-08, AT-09 and AT-10 and the audit `completeness` command already exist, so the work is running and reporting them once. The scenario suite maps each use case to its acceptance test or Vera scenario rather than adding new scenarios. The explanation review sheet, at least 30 explanations, is Siyabonga Jali's task |
| US-27 Test performance, failure and recovery | 5 | Yes | AT-12 (fail closed when a dependency is down) already exists, so its task is capturing the evidence. AT-14 and AT-15 come from US-23a and US-23b; if US-23b moves to Sprint 4 at the 30 December scrum, AT-15 moves with it. New: the Locust load test for AT-13 and the timed restore from a database export |
| US-29 Try to bypass the gateway and tamper with evidence | 2 (was 3) | Yes | Two of its four criteria are already tested: a token works only once (demo bank tests) and a changed audit event is caught (the audit tamper test and AT-10). Left: the bypass script for Docker Compose and Kubernetes, and logging any finding as a bug |

Order of work:

- Week 1 (4 to 10 January): US-24, then the US-25 spike; US-09, so M5's observability is shown; US-29.
- Week 2 (11 to 17 January): US-25, US-26 and US-27, then the feature freeze on 17 January.

Decisions and changes to the backlog:

- US-29 is re-estimated from 3 to 2 points. Sprint 4 total: 28 points (US-24 3, US-09 5, US-25 8, US-26 5, US-27 5, US-29 2).
- If US-23b (5) moves to Sprint 4 at the 30 December scrum, Sprint 4 holds 33 points, and US-25's Setups B and C run on a stated subset of tasks.
- US-09's health tile is the US-22.3 service health panel.
- US-24 uses Groq, the provider the explanation service already uses, and adds no paid service.
- US-25's Setup B needs a gateway setting that skips the risk check, recorded in an ADR.
- Security implications: the live model is untrusted input the gateway already guards (US-24); the AgentDojo tools are new tools in the registry and the policy and follow deny by default (US-25); the model key stays in `.env` and GitHub Actions secrets.

Actions (owner, due):

- Olusanya Mafe: update the product backlog and the board with the US-29 estimate and the notes above, by Sprint 4 planning on 4 January; Siyabonga Jali approves the backlog change
- Olusanya Mafe: check Groq's free limits for a full AgentDojo run before Sprint 4 planning
- Siyabonga Jali: prepare the explanation review sheet for US-26, by 11 January
