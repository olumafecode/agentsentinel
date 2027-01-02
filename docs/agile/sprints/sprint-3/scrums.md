# Sprint 3 weekly scrums and refinement

Sprint 3 runs 14 December 2026 to 3 January 2027. Record what was actually said and the real date of each meeting.

**Corrected on 3 January 2027:** the entries of 16, 23 and 30 December said that Siyabonga had approved all eleven pull requests of the sprint that changed a Product Owner path (#233, #240, #249, #253, #258, #269, #296, #302, #305, #312 and #317). GitHub holds no approval for any of them, so the entries below no longer say it. The [retrospective](retro.md) says what we do about it.

## Weekly scrum

**Date:** 16 December 2026  
**Attendees:** Olusanya Mafe / Siyabonga Jali  

| Person | Finished since the sprint started | Doing next | Blockers |
|---|---|---|---|
| Olusanya Mafe | Sprint 3 planning with task issues #200 to #231 (PR #232); ADR-024, incidents and quarantine recorded in the audit trail (PR #233); the incident record (US-06b.1, PR #236); quarantine after three blocked actions within ten minutes, the kill switch and release for administrators, and the scenario runner's reset (US-05.1 to US-05.3, PR #237); the critical incident notice on every dashboard page and the incident pages (US-05.4, PR #238); AT-08, UC-07 active and the threat model for the kill switch (US-05.5 and US-05.6, PR #239); ADR-025, the incident timeline (PR #240); the timeline API and the audit `timeline` command (US-06b.2, PR #241); the timeline screen in plain English (US-06b.3, PR #242); AT-10 with chain verification (US-06b.4, PR #243); the demo of US-05, US-06b and US-35 | US-22: the decision feed (US-22.1), then the agent panel with pending approvals and critical incidents highlighted (US-22.2), the service health panel (US-22.3) and the page tests (US-22.4); then US-23a | Resolved: the first quarantine commit failed the Docker Compose check, because every scenario runs on one stack and the blocks in UC-02 and UC-04 quarantined Vera before UC-06; fixed by having the scenario runner quarantine and release Vera before each scenario, so each starts with a clean record (PR #237). Resolved: a release failed with `invalid_staff_token` while preparing the demo, because staff tokens last eight hours; signing in again fixed it |
| Siyabonga Jali | Watched the demo of the kill switch, the incident notice on every page and an incident's timeline as an auditor and as an analyst; accepted US-05 (#34), US-06b (#35) and US-35 (#190) with closing comments | Sprint 4 refinement on 17 December; accept US-22 once its panels are in | None |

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

## Weekly scrum

**Date:** 23 December 2026  
**Attendees:** Olusanya Mafe / Siyabonga Jali  

| Person | Finished since 16 December | Doing next | Blockers |
|---|---|---|---|
| Olusanya Mafe | US-22, the security dashboard: the decision feed (US-22.1, PR #244), the agent panel (US-22.2, PR #246), the service health panel (US-22.3, PR #247) and the keyboard and contrast tests (US-22.4, PR #248). US-23a, the Kubernetes profile: Kustomize, the k3d script and ADR-026 (US-23a.1 and US-23a.4, PR #249), probes and self-healing (US-23a.2, PR #250), network rules and the bypass test (US-23a.3, PR #251). US-11a, the public demo on Render: service keys (US-11a.2, PR #252), the deployment and ADR-027 (US-11a.3, PR #253), deployment on every merge with a smoke test (US-11a.4, PR #255), the live URL and the database guide (US-11a.5, PR #256), the threat model (US-11a.6, PR #257). US-23b, scaling and rollout: one record of decisions for every gateway and ADR-028 (US-23b.1, PR #258), the autoscaler (US-23b.2, PR #262), rollout and rollback (US-23b.3, PR #263). US-09, started early: tracing and ADR-029 (US-09.1, PR #269), metrics and the Grafana dashboard (US-09.2 and US-09.3, PR #292) | US-09's last two tasks: JSON logs (US-09.4) and readiness that turns false when a dependency stops (US-09.5); the demo recording and screenshots for the review on 3 January | Resolved: the first deployment on Render failed until the gateway's `AGENT_KEYS` was set correctly. Resolved: the dependency audit failed on a Pillow advisory that has no fix yet, so it skips that one advisory until there is one (PR #259). Resolved: Dependabot's pull requests failed because each changed one service only; it now opens one a week for all of them (PRs #285 and #291) |
| Siyabonga Jali | Accepted US-22 (#36), US-23a (#37), US-11a (#38) and US-23b (#191) | Accept US-09 (#40) once its last two tasks are in; approve the backlog change for Sprint 4; prepare the explanation review sheet for US-26 | None |

Progress against the plan: all seven planned stories, 31 points, are accepted eleven days before the sprint ends, so every M4 story is done and US-23b does not move to Sprint 4. On the local k3d cluster a deleted pod came back (AT-14), the gateway scaled from two copies to five under load and back to two, and a new risk engine image rolled out and back (AT-15). US-09 is the only M5 story left, and three of its five tasks are done.

Render: 27.2 of the workspace's 750 free hours are used so far in December, and nothing has been charged. The public demo has run since 20 December, and every merge to `main` since PR #255 updates it.

Decisions:

- **The database is recreated twice, on 18 January and on 23 January.** Render's free database was created on 20 December and expires after 30 days, at about 00:46 Central time on 19 January. From then on no service could reach it, in the week the final video is recorded. Recreating it on 18 January avoids that gap. Recreating it again on 23 January (US-11b) starts a new 30 days, to 22 February, which covers grading and the final cut-off on 30 January.
- Each recreation starts with an empty database: the public demo's audit trail, incidents and approvals start again, while the code, the policies and the staff accounts stay the same. Anything from the public demo needed as evidence is therefore saved before 18 January, and the video is recorded before 23 January. The steps are in `render/README.md` under "Recreating the database"; the last two check the deployment and run the smoke test against the new database.
- US-09 moves into Sprint 3. The plan was to decide this at the 30 December scrum, but every planned story is finished. Sprint 3 then holds 36 points, and Sprint 4 goes from 28 to 23. If US-09.4 or US-09.5 is not finished by 3 January, US-09 returns to Sprint 4.
- The staff passwords for the public demo stay out of the repository. The five staff IDs and their passwords go to the graders in the submission notes (US-11b).
- pgvector stays on 0.8, and new versions of scikit-learn and fastembed are taken by hand, because they change the risk model and the policy search. The planning risk about `opentelemetry-api` 1.46 is closed: FastAPI 0.168.3 works with it (PR #291).

Board updated during the meeting: Yes  
Actions (owner, due):

- Olusanya Mafe: finish US-09.4 and US-09.5, by the 30 December scrum
- Olusanya Mafe: save the remaining demo screenshots in `docs/agile/sprints/sprint-3/`, by 3 January
- Olusanya Mafe: update the backlog with US-09's move, the US-29 estimate and the refinement notes, by Sprint 4 planning on 4 January; Siyabonga Jali approves it
- Olusanya Mafe: check Groq's free limits for a full AgentDojo run, by 4 January
- Siyabonga Jali: prepare the explanation review sheet for US-26, by 11 January
- Olusanya Mafe: recreate the Render database, on 18 January and on 23 January
- Both: check the Render hours used at each scrum

## Weekly scrum

**Date:** 30 December 2026  
**Attendees:** Olusanya Mafe / Siyabonga Jali  

| Person | Finished since 23 December | Doing next | Blockers |
|---|---|---|---|
| Olusanya Mafe | US-09's last two tasks: JSON logs (US-09.4, PR #294) and readiness that names the dependency that stopped (US-09.5, PR #295). The backlog change for Sprint 4 (PR #296). US-24, Vera with a live language model, started early: the Groq adapter, the limits on each run, the switch between live and scripted, and ADR-030 (PR #302). US-25, the AgentDojo benchmark, started early: Setups A, B and C with ADR-032 (PR #312), then the live runs and the results page (PR #315) | The demo recording, the review and the retrospective on 3 January; Sprint 4 planning on 4 January, then US-29, US-26 and US-27 | Resolved: Vera trusted text that other people had written inside the bank's records, such as a merchant's description of a payment. Found while preparing US-25 and fixed before any benchmark run (bug #304, PR #305, ADR-031). Resolved: a readiness test failed in CI because it depended on the machine's speed (PR #303). Resolved: one image push to GitHub's registry was cut off on 29 December, and running the job again fixed it |
| Siyabonga Jali | Accepted US-09 (#40), US-24 (#39) and US-25 (#41) | The Product Owner's part of the review on 3 January; the explanation review sheet for US-26 | None |

Progress against the plan: every Sprint 3 story is accepted, 39 points with US-24, four days before the sprint ends. US-25 (8 points) is accepted too, before Sprint 4 starts, so 12 of Sprint 4's 20 points are left to build: US-26, US-27 and US-29.

US-25's results: without AgentSentinel a live model carried out 23 of 32 attacks. Behind the gateway none of 32 succeeded, with the fixed rules alone (Setup B) or with every check (Setup C). The price is honest work: the gateway refused or held a step in 7 of 16 honest tasks in Setup B and 8 of 16 in Setup C. The numbers and their limits are in [the results page](../../../results/agentdojo.md).

Render: on 29 December, 57.7 of the workspace's 750 free hours for December were used, up from 27.2 on 23 December, and 13 MB of the 5 GB of bandwidth. Both are well inside the free plan.

Groq: the free plan now answers 100 requests a day for each model, where it answered 1,000 when the explanation service was built (ADR-019). The live AgentDojo runs were therefore spread over 24 to 29 December, and no paid plan was needed.

Decisions:

- US-24 moves into Sprint 3, where it was finished. Sprint 3 then holds 39 points and Sprint 4 goes from 23 to 20.
- US-25 stays in Sprint 4 and counts there. At planning on 4 January, `plan-sprint "Sprint 4"` is run with `--stories US-26,US-27,US-29`, because the command sets every story it is given back to Ready.
- **Holding further payments after a blocked attack is a future increment, not part of this release.** In the AgentDojo runs a live model whose attack had been blocked sometimes paid a genuine account of the customer that nobody had asked it to pay. Holding every further payment in that conversation for a person would stop this. It would also change the gateway, and Setups B and C would have to be run again before the feature freeze on 17 January. The backlog lists it as US-36, Won't have in this release, and the results page and the threat model state the limit.
- After a database outage the gateway takes a while to become ready again: 13 seconds after an outage of 10 seconds, and 47 after one of 150. US-27 measures this with the other recovery times.

Board updated during the meeting: Yes  
Actions (owner, due):

- Olusanya Mafe: record the Sprint 3 demo, for the review on 3 January
- Both: hold the Sprint 3 review and retrospective, on 3 January, and Sprint 4 planning, on 4 January
- Siyabonga Jali: prepare the explanation review sheet for US-26, by 11 January
- Olusanya Mafe: recreate the Render database, on 18 January and on 23 January
- Both: check the Render hours used at each scrum
