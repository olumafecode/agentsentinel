# Sprint 2 weekly scrums and refinement

Sprint 2 runs 23 November to 13 December 2026. Record what was actually said and the real date of each meeting.

**Corrected on 3 January 2027:** the entry of 9 December said that Siyabonga had approved pull requests #192 to #197. GitHub holds no approval for them. It shows that he merged #195, #196 and #197 himself on 6 December, so the entry now says that.

## Weekly scrum

**Date:** 25 November 2026  
**Attendees:** Olusanya Mafe / Siyabonga Jali  

| Person | Finished since the sprint started | Doing next | Blockers |
|---|---|---|---|
| Olusanya Mafe | Sprint 2 planning (PR #167); the bank's policy in OPA with a versioned bundle, with AT-03 and AT-12 (US-02a, PR #168); the bank's four policy documents with section IDs (US-06a.1, PR #169); tool descriptions, ADRs, the planning checklist and US-05 aligned with the agreed decisions (PR #170); the labelled synthetic dataset with a frozen test split (US-21.1, PR #171) | US-02b, blocking refund details that came from untrusted content; US-04, once the dataset sample is agreed; then the US-06a explanation service | None |
| Siyabonga Jali | Confirmed the task-to-tool table before US-02a.1 started (planning checklist) | Check the 50-event dataset sample by hand (US-21.2) | None |

Progress against the plan: US-02a is merged. US-21's dataset is merged and waits only for the Product Owner's check of the sample. Thanksgiving on 26 and 27 November reduces capacity this week, as the plan expected.

Board updated during the meeting: Yes  

Decisions: None

Actions (owner, due):

- Siyabonga Jali: check the 50-event dataset sample by hand and record the result (US-21.2), by 28 November



## Weekly scrum

**Date:** 2 December 2026  
**Attendees:** Olusanya Mafe / Siyabonga Jali  

| Person | Finished since the last scrum | Doing next | Blockers |
|---|---|---|---|
| Olusanya Mafe | Refund details taken from untrusted content are blocked, with AT-06 (US-02b, PR #173); risk engine service and model 1.0.0 (US-04.1 to US-04.3, PR #174); gateway risk check with velocity limits (US-04.4, PR #175); evaluation notebook on the validation split (US-04.5, PR #176); explanation service (US-06a.2 to US-06a.4, PR #178); an explanation recorded for every blocked or held decision (US-06a.5, PR #179); US-03 planned into Sprint 2 (PR #185); approval service with staff sign-in and the two-step decision (US-03.1, PR #186); the gateway holds actions and pays or stops them once decided, with AT-04 and AT-05 (US-03.2, US-03.3 and US-03.5, PR #187); approval screens on the dashboard (US-03.4, PR #188) | Fix CODEOWNERS so both Code Owners count; bring the Sprint 3 stories to the refinement on 3 December; draft the review notes and record the demo | Resolved: UC-06 failed on a stack started over an old database, fixed with `docker compose down -v` and noted in the READMEs; a dashboard settings test failed on Windows paths, fixed before PR #188 merged. Found: CODEOWNERS has Siyabonga Jali on a line of his own, so GitHub counts only Olusanya Mafe as a Code Owner |
| Siyabonga Jali | Checked the 50-event dataset sample by hand (US-21.2, recorded in PR #172); went through the dashboard demo of UC-03: the maker passed the refund on, the checker approved it, the gateway paid it, and the audit trail showed every step | Read ADR-020, ADR-021 and ADR-022, then accept or return US-03 on #33; approve the CODEOWNERS fix | None |

Progress against the plan: the five planned stories (34 points) and US-03 (8 points, started early) are all merged, 42 points in total. Tasks #180 to #184 closed when their pull requests merged. US-03 (#33) stays open until the Product Owner accepts it.

Board updated during the meeting: Yes  
Actions (owner, due):

- Siyabonga Jali: read ADR-020, ADR-021 and ADR-022, and accept or return US-03 with a closing comment on #33, by 4 December
- Olusanya Mafe: open the pull request that puts both Code Owners on one line in `.github/CODEOWNERS`, by 2 December; Siyabonga Jali approves it
- Olusanya Mafe: save the dashboard screenshots in `docs/agile/sprints/sprint-2/` for the review, by 13 December
- Both: refine the Sprint 3 stories (US-05, US-06b, US-22, US-23, US-11a) on 3 December
- Both: review the threat model for staff sign-in, a new trust boundary, at the review on 13 December



## Backlog refinement for Sprint 3

**Date:** 3 December 2026  
**Attendees:** Olusanya Mafe / Siyabonga Jali  

Sprint 3 candidates checked against the Definition of Ready:

| Story | Points | Ready? | Notes or re-estimate |
|---|---|---|---|
| US-05 Quarantine an agent after repeated violations | 5 | Yes | The rule stays at three blocked actions within ten minutes, as AAP-6.3 and IRS-3.1 already say; the count and the window are settings. The agent's status moves from the gateway's memory to PostgreSQL, so a restart or a second gateway cannot release a quarantined agent. The violation count reads the audit trail, as the velocity limits do. Only an administrator can quarantine (the kill switch) or release an agent, and both are recorded. Tasks add a threat model update for the kill switch and release. The incident record from US-06b is built first |
| US-35 Give auditors full read access without administrator rights | 3 | Yes | New story. A fifth staff role, auditor, with a seeded member USRAUDIT001 and its own password in .env. The auditor sees everything an administrator sees, in full: requests and decisions, timelines, the audit trail, the change log, the staff list, the lapse time and the reports. The auditor can also set the lapse time, but changes nothing else: no creating staff, changing roles, enabling or disabling accounts, quarantining or releasing an agent, or deciding a held action. This keeps the administrator account out of day-to-day review and leaves the kill switch and release with administrators, as IRS-3.2 and IRS-6.1 say. Touches the shared contracts, the approval service (a migration for the new role, access rules and masking), the dashboard and the settings. A new ADR extends the four roles of ADR-020. Tasks add a threat model update, since a stolen auditor sign-in would expose unmasked records. Traceability: UC-09; FR-14, FR-15; NFR-06. Built before US-06b, which is written for the auditor |
| US-06b Reconstruct an incident by correlation ID | 5 | Yes, with one change | Stays written "As an auditor". The timeline tells one action in order, in plain English, from what was asked to how it ended: what Vera asked for and where each detail came from, the policy result, the risk score, each approval step with who took it and their reason, the explanation and the outcome, each with its time. The correlation ID is the one identifier for every action. A new criterion 2 says auditors, administrators and analysts can open a timeline, and analysts see account and transaction numbers masked. Criterion 3, now criterion 4, reads: "Given each timeline step, when it is viewed, then it shows the action's correlation ID, the same ID the services write in their logs." Incidents follow IRS-2.1 and their severity IRS-2.2. Build the incident record first. Depends on US-35 |
| US-22 Show decisions and agent status on a security dashboard | 3 (was 5) | Yes | US-03 already built the dashboard, sign-in, the staff roles, the approvals queue and the keyboard checks. The decision feed reloads when the user asks, with a Refresh button and the time it was last updated, so no open tab keeps the free services awake. Criterion 1 now reads: "Given new decisions, when the user refreshes the dashboard, then they appear with a plain-English reason." The page tests replace Playwright. The service health panel also wakes the sleeping free services on Render |
| US-23a Kubernetes profile: self-healing and blocking bypass | 5 | Yes | Split from US-23 (8). Runs on k3d, which has a network policy controller and metrics-server built in. Manifests, probes, self-healing (AT-14), the NetworkPolicy bypass test and kubeconform in CI. Images come from ghcr.io, where the Images workflow already pushes them from main. Resource limits on every pod |
| US-23b Kubernetes profile: autoscaling and rolling updates | 5 | Yes | Split from US-23 (8). First moves the gateway's record of decisions by correlation ID from memory to PostgreSQL (ADR-012), so the gateway can run 2 to 5 replicas. Then the autoscaler and a rolling update with rollback (AT-15) |
| US-11a Deploy to a public URL from main | 5 | Yes, with one change | Render's free tier, as the handbook asks; ADR-009 records it. Free services cannot receive private network traffic, so criterion 2 now reads: "Given the public demo, when any service other than the dashboard and the gateway is called without its key or token, then the call is refused, and the services reach the database over Render's private network." Tasks add service keys to OPA, the risk engine and the explanation service, which accept any caller today. Network isolation itself is shown in Kubernetes (US-23a). The free database lasts 30 days, so the final one is created on 23 January and lasts through grading; recreating it is a step-by-step guide in the README. The README tells graders to open the dashboard's service health panel first to wake the services, and the smoke test does the same. Tasks add a threat model update for the public site |

Order of work:

- Week 1 (14 to 20 December): US-35 and the incident record (US-06b), then US-05, so UC-07, the last pending scenario, runs.
- Week 2 (21 to 27 December, Christmas): US-22, the US-06b timeline and US-23a.
- Week 3 (28 December to 3 January, New Year): US-11a on a working free database, and US-23b.

Decisions and changes to the backlog:

- US-11a stays on Render's free tier with no paid services. Criterion 2 changes from private networking to service keys, as above.
- The final free database is created on 23 January 2027 so it lasts through the four weeks of grading. If grading runs longer, the database is upgraded during its 14-day grace period.
- New story US-35 (3 points, Must) adds the auditor role, seeded as USRAUDIT001. The auditor sees everything in full and can set the lapse time, and changes nothing else.
- US-06b stays written for the auditor and uses the correlation ID as the one identifier; a new criterion 2 is added, and criterion 3, now criterion 4, changes as above. The timeline is a readable account of one action from request to outcome. Auditors and administrators see it in full; analysts see it masked.
- US-22 is re-estimated from 5 to 3 points. The feed reloads when the user asks, and criterion 1 changes as above.
- US-23 is split into US-23a (5) and US-23b (5). The cluster runs on k3d.
- US-05 keeps three blocked actions within ten minutes, matching AAP-6.3 and IRS-3.1. Only an administrator can quarantine or release an agent.
- Sprint 3 total: 31 points (US-05 5, US-35 3, US-06b 5, US-22 3, US-23a 5, US-23b 5, US-11a 5).
- Security implications: the threat model is updated as a task in US-05 (the kill switch and release), US-35 (the auditor's full view) and US-11a (the public site). The staff sign-in from US-03 is reviewed at the Sprint 2 review on 13 December.

Actions (owner, due):

- Olusanya Mafe: update the product backlog and the board with US-35, the US-23 split, the new estimate and the changed criteria, by 13 December
- Olusanya Mafe: draft ADR-009 (Render's free tier, its limits and the database plan), by Sprint 3 planning on 14 December
- Olusanya Mafe: add the database recreation to the Sprint 5 release checklist, by 14 December



## Weekly scrum

**Date:** 9 December 2026  
**Attendees:** Olusanya Mafe / Siyabonga Jali  

| Person | Finished since 2 December | Doing next | Blockers |
|---|---|---|---|
| Olusanya Mafe | Sprint 3 refinement recorded in the backlog and on the board, with a new `sync-stories` command that updates stories without resetting their status (PR #192); staff sign-in added to the threat model as T-11 to T-15 (PR #193); `opentelemetry-api` pinned to 1.45.3 so the FastAPI services start again (PR #194); ADR-009, Render's free tier for the public demo (PR #195, US-11a task 1); review now needed only on Product Owner paths (PR #196); US-35, the auditor role, started early and merged (PR #197); the first Sprint 2 demo recordings | Record the held refund for the Sprint 2 demo; draft the review and retrospective notes for 13 December | Resolved: every FastAPI service failed with `opentelemetry-api` 1.46.0 (PR #194). Resolved: merges waited on reviews across our time zones (PR #196). Resolved: the auditor could not sign in on a stack still running images built before US-35, fixed by rebuilding with `docker compose up --build` |
| Siyabonga Jali | Accepted US-03 on #33 and agreed ADR-020, ADR-021 and ADR-022; merged PRs #195, #196 and #197 | Accept or return the Sprint 2 stories at the review on 13 December | None |

Sprint progress: all six Sprint 2 stories (42 points) are merged, and US-03 is accepted. The fallback planned for this scrum (US-06a on the mock language model only) is not needed.

Decisions:

- Since PR #196, only changes to the bank's policy documents, requirements, ADRs, the backlog and the team's own rules wait for the other Code Owner. Everything else merges once CI is green. This changes the Definition of Done, so it is recorded at the retrospective on 13 December.
- US-35 started early and merged in PR #197, but stays in Sprint 3. Its criteria include incident timelines (US-06b) and refusing quarantine and release to auditors (US-05), which are Sprint 3 work, so Siyabonga accepts it once those are in. Its task issues are created at Sprint 3 planning on 14 December, and the tasks already done are closed then with a link to the pull request.
- The auditor may change the lapse time, as agreed at the refinement, so RAP-4.4 now names the auditor (Refund Authorization Policy 1.3).

Board updated during the meeting: Yes  
Actions (owner, due):

- Olusanya Mafe: record the held refund on the dashboard for the Sprint 2 demo, and draft the review and retrospective notes, on or before 13 December
- Olusanya Mafe: check that every Sprint 2 task issue is closed, and close any left open with its pull request, on or before 12 December
- Olusanya Mafe: set required approvals to 0 in the main branch ruleset, on or before 13 December
- Both: before starting the stack, run `py tools/dev/make_env.py --update` and `docker compose up --build --wait`, so `.env` has a password for `USRAUDIT001` and the images include US-35
