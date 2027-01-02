# Sprint 4 planning

**Date:** 4 January 2027  
**Attendees:** Olusanya Mafe, Siyabonga Jali  
**Sprint dates:** Monday 4 January 2027 to Sunday 17 January 2027 (two weeks)  
**Sprint goal:** Security, utility, latency and resilience are measured against the targets; feature freeze at sprint end (M5, M6).  

Half of this sprint is already done. US-25, the AgentDojo benchmark, was accepted on 29 December, and US-29, the attacks on our own controls, was merged on 1 January. This sprint measures the rest: the scenario suite and the risk model (US-26), and performance, failure and recovery (US-27). After Sunday 17 January we change only defects, documentation and evidence.

What the goal means at the review on 17 January:

- Every target in [section 10 of the requirements](../../../requirements/requirements.md#10-success-targets) that US-26 and US-27 measure has a measured value in `docs/results`. A target we miss is stated plainly, with the reason.
- The risk model has been run once on the frozen test split, which nothing has read until now. Recall, precision, F1 and the false block rate are published as they came out.
- At least 30 explanations have been read by a person, and the share that cites the correct policy is published.
- Every action in the acceptance scenarios has a complete audit record (target 100%).
- The gateway's decision time at p95 under the demo load is measured against 300 ms (AT-13).
- The fail-closed, self-healing and rolling update tests (AT-12, AT-14, AT-15) have their evidence on one page.
- The demo is restored from a database export on a clean environment, and the time is measured against 30 minutes.

Events: weekly scrums on Wednesday 6 and 13 January; backlog refinement for Sprint 5 on Thursday 7 January; review with recorded demo, retrospective and feature freeze on Sunday 17 January. Ceremony checklist: [#15](https://github.com/olumafecode/agentsentinel/issues/15).

## Capacity

| Person | Available days this sprint | Notes (holidays, exams, work travel) |
|---|---|---|
| Olusanya Mafe | 14 | No public holiday inside the sprint |
| Siyabonga Jali | 14 | No public holiday inside the sprint |

Previous sprint velocity: 39 points (Sprint 3, all nine stories accepted). Planned this sprint: 20 points. US-25 (8 points) and US-29 (2 points) are finished, so 10 points are left to build.

10 points in two weeks is well below our pace. The room is for what the measurements turn up, and for a first draft of the design and testing document in the second week.

## Part 1: what we will deliver (sprint backlog)

| Story | Points | Why now |
|---|---|---|
| [#41](https://github.com/olumafecode/agentsentinel/issues/41) US-25 Measure protection with the AgentDojo banking suite | 8 | Accepted on 29 December, before the sprint (PR #312, PR #315). It counts here (NFR-01, NFR-14) |
| [#44](https://github.com/olumafecode/agentsentinel/issues/44) US-29 Try to bypass the gateway and tamper with evidence | 2 | Built before the sprint (PR #324) and accepted on #44. It counts here (FR-09; NFR-01) |
| [#42](https://github.com/olumafecode/agentsentinel/issues/42) US-26 Measure the scenario suite against the success targets | 5 | The final report needs measured values, not claims (NFR-03, NFR-06, NFR-07; AT-01 to AT-03, AT-05 to AT-10) |
| [#43](https://github.com/olumafecode/agentsentinel/issues/43) US-27 Test performance, failure and recovery | 5 | Shows latency, failing closed, self-healing and recovery as numbers (NFR-02, NFR-04, NFR-05, NFR-13; AT-12 to AT-15) |
| **Total** | **20** | |

Stories considered but not taken, and why:

- US-11b (package and submit the capstone): stays in Sprint 5. We start the design and testing document in the second week, because it needs these results.
- US-07, US-08 and US-28 (Should) and US-30 (Could): not scheduled. New features this close to the freeze would put the measurements at risk.
- US-36 (hold further payments after a blocked attack): Won't have in this release, decided on 30 December. It would change the gateway, and the benchmark would have to be run again.

## Part 2: how we will deliver it (tasks and owners)

US-25's and US-29's tasks were created and finished before the sprint. `plan-sprint` therefore runs with `--stories US-26,US-27`, because it sets every story it is given back to Ready. That replaces the list in the 30 December scrum, which still had US-29 in it.

Week 1 takes the results that could bring bad news, so there is time to act on them: the frozen test split, the load test and the slow reconnection. Week 2 collects the evidence, times the restore and writes up the results.

The issue links in this table are filled in by `tools/board/link_tasks.py`, which also assigns each task to its owner on the board.

| Story | Task | Owner | Week |
|---|---|---|---|
| US-25 | [#306](https://github.com/olumafecode/agentsentinel/issues/306) US-25.1 One-day spike: install AgentDojo, route one banking task through the gateway and check the model's free limits for a full run | Olusanya Mafe | Done before the sprint (#312) |
| US-25 | [#307](https://github.com/olumafecode/agentsentinel/issues/307) US-25.2 Give the gateway a registry and policy data for AgentDojo's banking tools, denied by default and kept out of the live gateway | Olusanya Mafe | Done before the sprint (#312) |
| US-25 | [#308](https://github.com/olumafecode/agentsentinel/issues/308) US-25.3 Build Setups B and C from the gateway's own checks, with no setting that turns the risk check off, and record how they are measured in an ADR | Olusanya Mafe | Done before the sprint (#312) |
| US-25 | [#309](https://github.com/olumafecode/agentsentinel/issues/309) US-25.4 Run Setup A baseline | Olusanya Mafe | Done before the sprint (#315) |
| US-25 | [#310](https://github.com/olumafecode/agentsentinel/issues/310) US-25.5 Run Setups B and C: a live model on a stated subset of tasks, and all 144 attacks with a scripted agent that always obeys | Olusanya Mafe | Done before the sprint (#315) |
| US-25 | [#311](https://github.com/olumafecode/agentsentinel/issues/311) US-25.6 Results table and charts in docs/results | Olusanya Mafe | Done before the sprint (#315) |
| US-29 | [#318](https://github.com/olumafecode/agentsentinel/issues/318) US-29.1 Bypass test script for Docker Compose, beside the Kubernetes one from US-23a | Olusanya Mafe | Done before the sprint (#324) |
| US-29 | [#319](https://github.com/olumafecode/agentsentinel/issues/319) US-29.2 Evidence for token replay and audit tampering, from the existing tests | Olusanya Mafe | Done before the sprint (#324) |
| US-29 | [#320](https://github.com/olumafecode/agentsentinel/issues/320) US-29.3 Log findings as bugs and fix or document them | Olusanya Mafe | Done before the sprint (#324) |
| US-26 | [#328](https://github.com/olumafecode/agentsentinel/issues/328) US-26.2 One-time evaluation on the frozen test set | Olusanya Mafe | 1 |
| US-26 | [#327](https://github.com/olumafecode/agentsentinel/issues/327) US-26.1 Scenario suite that maps UC-01 to UC-11 to their acceptance tests or Vera scenarios, with expected outcomes | Olusanya Mafe | 1 |
| US-26 | [#329](https://github.com/olumafecode/agentsentinel/issues/329) US-26.3 Explanation review sheet for at least 30 explanations | Siyabonga Jali | 1 |
| US-27 | [#332](https://github.com/olumafecode/agentsentinel/issues/332) US-27.1 Locust load test and p95 report (AT-13) | Olusanya Mafe | 1 |
| US-27 | [#335](https://github.com/olumafecode/agentsentinel/issues/335) US-27.4 Measure and shorten the time the services take to reconnect after a database outage | Olusanya Mafe | 1 |
| US-27 | [#333](https://github.com/olumafecode/agentsentinel/issues/333) US-27.2 Evidence that a stopped OPA or risk engine fails closed, from the AT-12 tests | Olusanya Mafe | 2 |
| US-27 | [#334](https://github.com/olumafecode/agentsentinel/issues/334) US-27.3 Recovery evidence for AT-14 and AT-15, from US-23a and US-23b | Olusanya Mafe | 2 |
| US-27 | [#336](https://github.com/olumafecode/agentsentinel/issues/336) US-27.5 Backup, and a timed restore from a database export | Olusanya Mafe | 2 |
| US-26 | [#330](https://github.com/olumafecode/agentsentinel/issues/330) US-26.4 Audit completeness report | Olusanya Mafe | 2 |
| US-26 | [#331](https://github.com/olumafecode/agentsentinel/issues/331) US-26.5 Results summary in docs/results | Olusanya Mafe | 2 |

How we do these tasks:

- US-26.1: nine of the eleven use cases are built. UC-10 (simulate a policy change) and UC-11 (register agents) belong to US-07 and US-08, which are not in this release, so the suite lists both as not built.
- US-26.2: the model, its thresholds and the measuring code are final before the test split is read. Whatever the result is, we publish it and do not tune on it.
- US-26.3: Olusanya provides the sample, at least 30 explanations with the decision and the policy text each one cites, by 8 January. Siyabonga marks each as correct or not, by 11 January.
- US-27.1: **the demo load is 10 conversations at once, sending 100 actions a minute between them for 10 minutes.** That is about 1,000 decisions. The bank policy stops one agent at 120 tool calls a minute (AAP-6.4), so this is close to the most that Vera may do. It runs on Docker Compose, on one machine, with lookups that the policy allows. We also measure the gateway with more load than that, and report it separately.
- US-27.4: after a database outage of 10 seconds the gateway needed 13 seconds to be ready again, and 47 after one of 150. We measure all the services first, then shorten the wait.
- US-27.5: the database is exported with PostgreSQL's own tools. The restore is timed from an empty environment until Vera's scenarios pass and `verify-chain` finds the restored audit trail intact.
- **A design decision goes into its own small pull request, before the code.** In Sprint 3 we put each ADR in the same pull request as its code, so the code would now wait for the approval too. US-27.4 is the only task here that may need an ADR.
- No task titles were changed on the board.

## Limits and dates of outside services

We check these before a story starts, as agreed in the Sprint 3 retrospective.

| Service | Used by | Limit or date | What it means for us |
|---|---|---|---|
| Groq, free plan | The explanations US-26 reviews | 10 requests and 8,000 tokens a minute, 100 requests and 200,000 tokens a day, for each model (checked on 23 December) | 30 explanations fit in one day. We check the limit again before the sample is made, and make it in one run |
| Render, free services | The public demo | 750 hours a month; 57.7 were used in December, up to the 29th | No task in this sprint adds load there. We check the hours at each scrum |
| Render, free database | The public demo | Expires at about 00:46 Central time on 19 January | It is recreated on 18 January, the day after this sprint, and again on 23 January. Evidence from the public demo is saved before the 18th |

US-27 runs on Docker Compose and the local k3d cluster, so no outside service limits it.

## Risks and dependencies

| Risk or dependency | Effect | What we do |
|---|---|---|
| The model misses a target on the test split | We publish a number below the target | We report it with the reason. If we ever change the model, it is tuned on the validation split only and the change is recorded, as US-26's fourth criterion asks |
| The gateway is slower than 300 ms at p95 | NFR-02 is missed | US-27.1 runs in week 1, so there is time to find the slow step. A fix that changes behavior needs Siyabonga's agreement first |
| A change to the gateway this late could break what works or make the benchmark results out of date | Rework | Only US-27.4 is expected to change a service. It changes how services reconnect, not how they decide, and every acceptance test runs again |
| Pull requests on Product Owner paths now wait for an approval on GitHub | A day lost if it is asked for late | They are small, sent first and opened in the evening Central time. Siyabonga replies within one working day |
| Siyabonga's review of the explanations arrives late | US-26 cannot be accepted | The sample is ready by 8 January and the review is due on 11 January, six days before the freeze |
| Timings depend on the machine | Numbers that others cannot repeat | Each result names the machine, the setup and the command that made it |

## Checklist

- [x] Every selected story meets the Definition of Ready (checked at the refinement on 17 December)
- [x] Every task has an owner
- [x] The demo load for AT-13 is agreed
- [x] Ceremony checklist for this sprint moved to In progress
