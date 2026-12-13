# Sprint 3 planning

**Date:** 14 December 2026  
**Attendees:** Olusanya Mafe, Siyabonga Jali  
**Sprint dates:** Monday 14 December 2026 to Sunday 3 January 2027 (three calendar weeks, about two weeks of effort)  
**Sprint goal:** Approvals, quarantine, incident timeline, dashboard, Kubernetes profile and public deployment are working (M4).  

Approvals arrived early, in Sprint 2 (US-03), and the auditor role (US-35) was merged on 6 December. This sprint builds the rest of the goal. Christmas Day and New Year's Day fall inside it, so the calendar plans about two weeks of effort across three weeks.

What the goal means at the review on 3 January:

- UC-07: an agent that keeps trying blocked actions is stopped. Its third blocked action within ten minutes is refused, the agent is quarantined, and every later call is denied (AT-08). A critical incident and a notification appear on the dashboard. Only an administrator can quarantine or release an agent, and both are recorded. UC-07 was the last pending scenario, so all seven of Vera's scenarios now run.
- An incident opened by its correlation ID shows a timeline in plain English, from what was asked to how it ended, with each step's time and who or what took it (AT-10). `verify-chain` passes over its events. Auditors and administrators see it in full; analysts see account and transaction numbers masked.
- The dashboard shows new decisions with a plain-English reason when the user refreshes it. Pending approvals and critical incidents are highlighted with a link to their detail. Every control can be reached by keyboard, and text meets WCAG AA contrast.
- On a local k3d cluster, a deleted gateway or risk engine pod comes back on its own (AT-14), and the agent cannot reach the bank API directly. Two gateway replicas make one decision per correlation ID, the autoscaler adds replicas under load, and a new risk engine image rolls out and rolls back (AT-15).
- A merge to `main` updates the public demo on Render's free tier. The smoke test checks every service's health, one ALLOW and one BLOCK. Internal services refuse any call without their key.
- US-35 is accepted once the incident timelines and the refusal to let auditors quarantine or release an agent are in.

Events: weekly scrums on Wednesday 16, 23 and 30 December; backlog refinement for Sprint 4 on Thursday 17 December; review with recorded demo and retrospective on Sunday 3 January. Christmas Day is Friday 25 December and New Year's Day is Friday 1 January. Ceremony checklist: [#14](https://github.com/olumafecode/agentsentinel/issues/14).

## Capacity

| Person | Available days this sprint | Notes (holidays, exams, work travel) |
|---|---|---|
| Olusanya Mafe | 14 | Christmas and New Year; about two weeks of effort over three calendar weeks |
| Siyabonga Jali | 14 | Christmas and New Year; about two weeks of effort over three calendar weeks |

Previous sprint velocity: 42 points (Sprint 2, all six stories accepted). Planned this sprint: 31 points. US-35 (3 points) is already merged, so 28 points are left to build.

28 points in about two weeks of effort is Sprint 2's pace of 42 points in three weeks. Sprint 3 also uses two platforms we have not run before, Render and k3d, so the milestone M4 stories come first and we check progress at the 23 December scrum.

## Part 1: what we will deliver (sprint backlog)

| Story | Points | Why now |
|---|---|---|
| [#34](https://github.com/olumafecode/agentsentinel/issues/34) US-05 Quarantine an agent after repeated violations | 5 | Stops an agent that keeps trying blocked actions, and makes UC-07, the last pending scenario, run (FR-08, FR-09, FR-16, FR-18, FR-20; AT-08) |
| [#190](https://github.com/olumafecode/agentsentinel/issues/190) US-35 Give auditors full read access without administrator rights | 3 | Merged early in PR #197. Accepted once US-06b's timelines and US-05's refusals are in (FR-14, FR-15; NFR-06) |
| [#35](https://github.com/olumafecode/agentsentinel/issues/35) US-06b Reconstruct an incident by correlation ID | 5 | Auditors need the story of one action from request to outcome, and US-05's quarantine creates incidents (FR-13, FR-14, FR-15; AT-10) |
| [#36](https://github.com/olumafecode/agentsentinel/issues/36) US-22 Show decisions and agent status on a security dashboard | 3 | Staff see decisions, agent status and service health in one place, and the health panel wakes the free services on Render (FR-15, FR-20; NFR-12) |
| [#37](https://github.com/olumafecode/agentsentinel/issues/37) US-23a Deploy a Kubernetes profile that self-heals and blocks bypass | 5 | Shows that the network, not only the gateway, stops the agent reaching the bank directly (FR-09, FR-19; NFR-01, NFR-04, NFR-10; AT-14) |
| [#191](https://github.com/olumafecode/agentsentinel/issues/191) US-23b Scale the gateway and roll out updates on Kubernetes | 5 | Scaling and rolling updates, once the gateway's decision record is shared between replicas (NFR-03, NFR-04, NFR-05, NFR-10; AT-15) |
| [#38](https://github.com/olumafecode/agentsentinel/issues/38) US-11a Deploy to a public URL from main | 5 | The handbook asks for a deployment on a free tier, and ADR-009 is already accepted (NFR-04, NFR-14) |
| **Total** | **31** | |

Stories considered but not taken, and why:

- US-09 (health, latency, error and decision metrics): stays in Sprint 4. If we are ahead at the 30 December scrum, we start it early, because Sprint 4 already holds 29 points of measurement work.
- US-24 (Vera with a live language model): stays in Sprint 4 with the measurements it serves.
- US-07 and US-08 (Should): not scheduled. They come back only if the Must stories finish early.

## Part 2: how we will deliver it (tasks and owners)

Tasks are created with `plan-sprint` on 14 December and assigned on the board. As in Sprint 2, the owners are the people who will do the work. Olusanya builds. Siyabonga reviews the pull requests that change Product Owner paths, such as each story's ADR, and accepts each story with a comment on its issue as soon as it is finished, as he did in Sprint 2. Since PR #196, every other pull request merges once CI is green (Sprint 2 retrospective).

US-35's five tasks and US-11a.1 were finished before the sprint. `plan-sprint` still creates their issues, so they are closed at planning with a link to PR #197 or PR #195.

Week 1 builds what other stories wait for: the incident record, then quarantine. Week 2 is Christmas week and covers the dashboard, the rest of the timeline and the first Kubernetes story. Week 3 deploys the public demo and finishes Kubernetes.

The issue links in this table are filled in by `tools/board/link_tasks.py`, which also assigns each task to its owner on the board.

| Story | Task | Owner | Week |
|---|---|---|---|
| US-35 | [#206](https://github.com/olumafecode/agentsentinel/issues/206) US-35.1 Auditor role in the shared contracts and the approval service: database migration, access rules and unmasked view | Olusanya Mafe | Done before the sprint (#197) |
| US-35 | [#207](https://github.com/olumafecode/agentsentinel/issues/207) US-35.2 Seed USRAUDIT001 with its own password setting | Olusanya Mafe | Done before the sprint (#197) |
| US-35 | [#208](https://github.com/olumafecode/agentsentinel/issues/208) US-35.3 Dashboard menu and pages for the auditor, with a test for every refused action | Olusanya Mafe | Done before the sprint (#197) |
| US-35 | [#209](https://github.com/olumafecode/agentsentinel/issues/209) US-35.4 ADR for the auditor role, extending the four roles in ADR-020 | Olusanya Mafe | Done before the sprint (#197) |
| US-35 | [#210](https://github.com/olumafecode/agentsentinel/issues/210) US-35.5 Threat model update for the auditor's full view | Olusanya Mafe | Done before the sprint (#197) |
| US-11a | [#226](https://github.com/olumafecode/agentsentinel/issues/226) US-11a.1 ADR-009: Render's free tier, its limits and the database plan | Olusanya Mafe | Done before the sprint (#195) |
| US-06b | [#211](https://github.com/olumafecode/agentsentinel/issues/211) US-06b.1 Incident record and creation rules (IRS-2.1 and IRS-2.2) | Olusanya Mafe | 1 |
| US-05 | [#200](https://github.com/olumafecode/agentsentinel/issues/200) US-05.1 Violation counter: three blocked actions within ten minutes, as AAP-6.3 and IRS-3.1 set, held as settings | Olusanya Mafe | 1 |
| US-05 | [#201](https://github.com/olumafecode/agentsentinel/issues/201) US-05.2 Quarantine state stored in PostgreSQL and enforced by the gateway | Olusanya Mafe | 1 |
| US-05 | [#202](https://github.com/olumafecode/agentsentinel/issues/202) US-05.3 Kill switch and release action for administrators | Olusanya Mafe | 1 |
| US-05 | [#203](https://github.com/olumafecode/agentsentinel/issues/203) US-05.4 Critical incident notification on the dashboard | Olusanya Mafe | 1 |
| US-05 | [#204](https://github.com/olumafecode/agentsentinel/issues/204) US-05.5 Scenario test AT-08 | Olusanya Mafe | 1 |
| US-05 | [#205](https://github.com/olumafecode/agentsentinel/issues/205) US-05.6 Threat model update for the kill switch and release | Olusanya Mafe | 1 |
| US-06b | [#212](https://github.com/olumafecode/agentsentinel/issues/212) US-06b.2 Timeline API ordered by correlation ID | Olusanya Mafe | 2 |
| US-06b | [#213](https://github.com/olumafecode/agentsentinel/issues/213) US-06b.3 Timeline screen in plain English for auditors, administrators and analysts | Olusanya Mafe | 2 |
| US-06b | [#214](https://github.com/olumafecode/agentsentinel/issues/214) US-06b.4 Replay test AT-10 including chain verification | Olusanya Mafe | 2 |
| US-22 | [#215](https://github.com/olumafecode/agentsentinel/issues/215) US-22.1 Decision feed with reasons, risk scores and filters, refreshed when the user asks | Olusanya Mafe | 2 |
| US-22 | [#216](https://github.com/olumafecode/agentsentinel/issues/216) US-22.2 Agent status panel, with pending approvals and critical incidents highlighted | Olusanya Mafe | 2 |
| US-22 | [#217](https://github.com/olumafecode/agentsentinel/issues/217) US-22.3 Service health panel, which also wakes the free services on Render | Olusanya Mafe | 2 |
| US-22 | [#218](https://github.com/olumafecode/agentsentinel/issues/218) US-22.4 Keyboard, contrast and page-structure tests for the new pages | Olusanya Mafe | 2 |
| US-23a | [#219](https://github.com/olumafecode/agentsentinel/issues/219) US-23a.1 Helm chart or Kustomize: Deployments, Services, ConfigMaps, Secrets, resource limits | Olusanya Mafe | 2 |
| US-23a | [#220](https://github.com/olumafecode/agentsentinel/issues/220) US-23a.2 Readiness and liveness probes | Olusanya Mafe | 2 |
| US-23a | [#221](https://github.com/olumafecode/agentsentinel/issues/221) US-23a.3 NetworkPolicy and a bypass test | Olusanya Mafe | 2 |
| US-23a | [#222](https://github.com/olumafecode/agentsentinel/issues/222) US-23a.4 k3d setup script and kubeconform validation in CI | Olusanya Mafe | 2 |
| US-11a | [#227](https://github.com/olumafecode/agentsentinel/issues/227) US-11a.2 Service keys for OPA, the risk engine and the explanation service | Olusanya Mafe | 3 |
| US-11a | [#228](https://github.com/olumafecode/agentsentinel/issues/228) US-11a.3 Deploy the services and the free PostgreSQL database | Olusanya Mafe | 3 |
| US-11a | [#229](https://github.com/olumafecode/agentsentinel/issues/229) US-11a.4 CD job on merge to main with a post-deploy smoke test that wakes each service first | Olusanya Mafe | 3 |
| US-11a | [#230](https://github.com/olumafecode/agentsentinel/issues/230) US-11a.5 Show the live URL in the README and the build SHA in the dashboard footer, with a guide to recreating the free database | Olusanya Mafe | 3 |
| US-11a | [#231](https://github.com/olumafecode/agentsentinel/issues/231) US-11a.6 Threat model update for the public site | Olusanya Mafe | 3 |
| US-23b | [#223](https://github.com/olumafecode/agentsentinel/issues/223) US-23b.1 Move the gateway's record of decisions by correlation ID to PostgreSQL (ADR-012) | Olusanya Mafe | 3 |
| US-23b | [#224](https://github.com/olumafecode/agentsentinel/issues/224) US-23b.2 Horizontal Pod Autoscaler with metrics-server | Olusanya Mafe | 3 |
| US-23b | [#225](https://github.com/olumafecode/agentsentinel/issues/225) US-23b.3 Rolling update and rollback script | Olusanya Mafe | 3 |

Changes from the suggested tasks:

- US-05.2: the quarantine is stored in PostgreSQL, so restarting the gateway or running a second one cannot release an agent (refinement, 3 December).
- US-05.3: the auditor is refused too, as US-35's third criterion and ADR-023 require, with a test.
- US-06b.3: auditors open timelines in full, as US-35's first criterion requires.
- US-23a.1: we use Kustomize rather than Helm, because it is built into `kubectl` and the profile needs no templating. The US-23a ADR records the choice.
- US-11a.3: the first deployment checks that Render's default database user can create the four limited roles before anything else is built on it (ADR-009). The database made now is a working one; the final database is created on 23 January (US-11b).
- Each story that makes a design decision adds its ADR in the same pull request, as in Sprint 2.
- No task titles were changed on the board.

## Risks and dependencies

| Risk or dependency | Effect | What we do |
|---|---|---|
| Christmas and New Year fall inside the sprint | About two weeks of effort for 28 points | The M4 stories (US-05, US-06b, US-22) come first, because M4 is due on 3 January. Check at the 23 December scrum. If we are behind at the 30 December scrum, US-23b moves to Sprint 4, since M5 is due on 17 January |
| US-05 needs US-06b's incident record; US-22's panels show US-05's quarantine and incidents; US-23b needs US-23a's cluster; US-11a's guide sends graders to US-22's health panel | Later tasks wait on earlier ones | The week order above |
| Render's default database user may not be able to create the four limited roles | The deployment plan changes | US-11a.3 checks it first; if it cannot, ADR-009 is revisited before going further |
| Render's free services sleep after 15 minutes, and a workspace gets 750 free hours a month | The first request waits up to a minute; running out suspends every service | Nothing pings the services. The smoke test and the health panel wake them. We check the hours used in Render at each scrum |
| Render pulls the images from ghcr.io | A deploy fails if Render cannot read the packages | At the first deployment, either make the packages public, as the repository is, or give Render a read-only registry token |
| The free database expires 30 days after it is created | A database made this sprint expires in late January | The final database is created on 23 January (US-11b), with the 14-day grace period as the fallback (ADR-009) |
| The deployment needs secrets: service keys, database passwords and the deploy trigger | A leak would expose the public demo | Secrets live only in Render's environment settings and in GitHub Actions secrets, never in the repository (US-11a's third criterion) |
| The gateway keeps its record of decisions per process (ADR-012) | Two replicas could act on one correlation ID twice | US-23b.1 moves the record to PostgreSQL before the autoscaler (US-23b.2) is added |
| A Kubernetes cluster in CI would slow every pull request | Long CI runs | CI checks every manifest with kubeconform. The self-healing, bypass, scaling and rollout tests run on the local k3d cluster and are recorded for the review |
| k3d runs every service on one laptop | Pods may not start if Docker Desktop runs out of memory | Every pod has resource limits, and the setup script checks that Docker, k3d and `kubectl` are installed. Docker Compose stays the everyday profile |
| `opentelemetry-api` 1.46.0 still breaks FastAPI | A Dependabot bump would turn every service red | Close those pull requests until FastAPI supports it (Sprint 2 review) |

## Checklist

- [x] Every selected story meets the Definition of Ready (checked at the refinement on 3 December)
- [x] Every task has an owner
- [x] Ceremony checklist for this sprint moved to In progress
- [x] Tasks finished before the sprint are closed with their pull requests: US-35.1 to US-35.5 (#197) and US-11a.1 (#195)
