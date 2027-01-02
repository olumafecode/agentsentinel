# Sprint 3 review

**Date:** 3 January 2027  
**Attendees:** Olusanya Mafe / Siyabonga Jali  
**Demo recordings (for the Product Owner):**

- Kill switch, critical incident notice and incident timeline (US-05, US-06b, US-35): https://drive.google.com/file/d/1WUZxJh0IFlH1P3HweqzM7Ge0exVNTO6P/view?usp=sharing
- Overview: what needs attention, agent status and service health (US-22): https://drive.google.com/file/d/1GoH4IycvlaKWbbv0x2VIaHSaiNus18sN/view?usp=sharing
- Kubernetes: self-healing, NetworkPolicy, the bypass test and Vera's scenarios in the cluster (US-23a): https://drive.google.com/file/d/1Utl1zIJ57hVz4kEBXZdNmjOC2N2OMSQY/view?usp=sharing
- Kubernetes profile, scaling and rolling updates (US-23a, US-23b): https://drive.google.com/file/d/11hnrlIQJ_0e99xJ7tg_uCtFExmLFWjnv/view?usp=sharing
- Public demo: the Deploy run and its smoke test (US-11a): https://drive.google.com/file/d/1ZCgZGhDSZ6XvKkOvpu-uvRDVlxLq-5Hf/view?usp=sharing
- Live Vera, metrics and traces (US-24, US-09): https://drive.google.com/file/d/1Kjd45doYkfItFOQRFJUmyAJZWOm0rixR/view?usp=sharing
- Service health checks: https://drive.google.com/file/d/1GH7DgcuTByMURe4nioqnA2P3tGJ4SgsD/view?usp=sharing

## Sprint goal

Approvals, quarantine, incident timeline, dashboard, Kubernetes profile and public deployment are working (milestone M4).

Met? Yes. What planning said the goal means, and what we have:

- UC-07: Vera's third blocked action within ten minutes quarantines her, and every later call is denied (AT-08). A critical incident and a notice appear on every dashboard page. Only an administrator can quarantine or release an agent, and both are recorded. All seven of Vera's scenarios now run.
- An incident opened by its correlation ID shows a timeline in plain English, with each step's time and who or what took it (AT-10). `verify-chain` passes over its events. Analysts see account and transaction numbers masked.
- The overview shows new decisions with a plain-English reason when the user refreshes it, and highlights held approvals and critical incidents. Every control can be reached by keyboard, and text meets WCAG AA contrast.
- On a local k3d cluster a deleted gateway or risk engine pod comes back on its own (AT-14), and the agent cannot reach the bank directly. Two gateways make one decision for each correlation ID, the autoscaler adds copies under load, and a new risk engine image rolls out and back (AT-15).
- A merge to `main` updates the public demo at https://agentsentinel-dashboard.onrender.com. The smoke test checks every service's health, one ALLOW and one BLOCK. Internal services refuse any call without their key.
- US-35 is accepted, with the timelines and the refusal to let auditors quarantine or release an agent.

The seven planned stories were accepted by 23 December. US-09 and US-24 were then pulled in from Sprint 4, and both are accepted.

Eleven of the sprint's pull requests changed a Product Owner path and were merged without the Product Owner's approval on GitHub. The [retrospective](retro.md) names them and says what we change.

## Stories

| Story | Points | Accepted by Product Owner? | Evidence (pull request, tests, recording) |
|---|---|---|---|
| US-05 Quarantine an agent after repeated violations | 5 | Accepted on #34, by 16 December | PR #233 and #237 to #239; `tests/acceptance/test_at08_repeated_violations.py`, `test_kill_switch_and_release.py` and `test_incident_notification.py`; the kill switch recording |
| US-35 Give auditors full read access without administrator rights | 3 | Accepted on #190, by 16 December | PR #197; `tests/acceptance/test_auditor_role.py`; the kill switch recording |
| US-06b Reconstruct an incident by correlation ID | 5 | Accepted on #35, by 16 December | PR #236 and #240 to #243; `tests/acceptance/test_at10_incident_replay.py`; the kill switch recording |
| US-22 Show decisions and agent status on a security dashboard | 3 | Accepted on #36, by 23 December | PR #244 and #246 to #248; `tests/acceptance/test_decision_feed.py`, `test_agent_status.py` and `test_service_health.py`; the overview recording |
| US-23a Deploy a Kubernetes profile that self-heals and blocks bypass | 5 | Accepted on #37, by 23 December | PR #249 to #251; `tests/test_kubernetes_manifests.py` and `test_kubernetes_cluster.py`; AT-14 and the bypass test on k3d; both Kubernetes recordings |
| US-11a Deploy to a public URL from main | 5 | Accepted on #38, by 23 December | PR #195, #252, #253 and #255 to #257; `tests/acceptance/test_service_keys.py` and `test_smoke_scenarios.py`; the Deploy workflow; the public demo recording |
| US-23b Scale the gateway and roll out updates on Kubernetes | 5 | Accepted on #191, by 23 December | PR #258, #262 and #263; `tests/acceptance/test_two_gateways.py` and `test_gateway_load.py`; AT-15 on k3d; the scaling recording |
| US-09 Expose health, latency, error and decision metrics | 5 | Accepted on #40, by 28 December | PR #269, #292, #294, #295 and #303; `tests/acceptance/test_tracing.py`, `test_metrics.py`, `test_logs.py` and `test_stopped_dependency.py`; the live Vera and metrics recording |
| US-24 Run Vera with a live LLM through a provider adapter | 3 | Accepted on #39, by 28 December | PR #302; `tests/acceptance/test_live_vera.py`; the recorded run in `apps/banking-agent/runs`; the live Vera and metrics recording |

**Velocity:** 39 points accepted out of 39 planned (31 at planning, plus 5 for US-09 on 23 December and 3 for US-24 on 30 December).

## Milestone M4: human governance and incident operations

- [x] AT-05, AT-08 and AT-10 pass in CI, and all seven of Vera's scenarios pass in the Compose stack
- [x] AT-14 and AT-15 pass on the local k3d cluster
- [x] `verify-chain` and `completeness` pass after Vera's scenarios run in the Compose stack
- [x] Milestone M4 closed on GitHub

Signed off by: Siyabonga Jali, Product Owner  
Date: 3 January 2027

## Changes from the plan

- US-09 and US-24 were pulled in from Sprint 4, because every planned story was accepted eleven days before the sprint ended.
- US-25, the AgentDojo benchmark, was built early too and accepted on 29 December. It stays in Sprint 4 and counts there. Its results are in [docs/results](../../../results/agentdojo.md).
- US-29, the attacks on our own controls, was merged on 1 January (PR #324). It counts in Sprint 4 too.
- US-23a uses Kustomize, as planned. US-11a.3 found that Render's default database user is not a superuser, so the setup was changed to work without one (ADR-027).
- Render's free database expires on 19 January, in the week of the final video. We recreate it on 18 January and again on 23 January.
- Not planned, done during the sprint:
  - Vera trusted text that other people had written inside the bank's records. Found while preparing US-25 and fixed before any benchmark run (bug #304, PR #305, ADR-031)
  - Dependabot opens one pull request for all services instead of one for each (PR #285 and #291), and leaves pgvector's major versions alone (PR #261)
  - the dependency audit skips one Pillow advisory until it has a fix (PR #259)
  - OPA updated to 1.23.3 (PR #254), and CI tests with the version the stack runs (PR #312)

## Threat model reviewed

Stories this sprint touched these threats. Their controls and tests are in `docs/architecture/threat-model.md`.

- T-01 prompt injection: US-24, and text inside bank records (PR #305)
- T-04 data exfiltration and T-06 policy bypass: US-23a, the NetworkPolicy and the bypass test
- T-05 runaway actions: US-05 (AT-08)
- T-07 audit tampering: US-06b (AT-10)
- T-09 service failure: US-23a and US-23b (AT-14, AT-15)
- T-15 and T-16, what staff and the auditor can see: US-35, US-06b and US-22

Added this sprint: T-17, misuse of the kill switch (US-05); T-18 to T-21, the public demo (US-11a); T-22, one action run twice (US-23b); T-23, traces, metrics and logs (US-09).

Changes agreed: None

## Board evidence

- Burn-up chart screenshot, taken before US-24's five tasks were moved into the sprint:
![Sprint 3 burn-up](Sprint-3-burn-up.jpeg)
- Points-by-status chart screenshot:
![Sprint 3 points by status](Sprint-3-points-by-status.jpeg)
- The public demo, with the commit it was built from in the footer, and the same commit on `main`:
![Build in the footer](Sprint-3-build-SHA-footer.png)
![The commit on main](Sprint-3-SHA-main-deployed-footer-dashboard.png)
- The critical incident notice on the dashboard:
![Critical incident notice](Sprint-3-Notification-critical-incident.jpeg)
- The bank policy stopped, and the gateway not ready because of it:
![Bank policy stopped](Sprint-3-Bankpolicy-OPA-notready.jpeg)
- The Grafana dashboard:
![Grafana dashboard](Sprint-3-Grafana-dashboard-actions.jpeg)
- Self-healing on the k3d cluster:
![Self-healing](Sprint-3-k8s-cluster-heal.png)
- The autoscaler under load:
![Autoscaler](Sprint-3-autoscaler.png)
- A rollout and its rollback:
![Rollout](Sprint-3-rollout.png)

## Backlog changes agreed

- Stories returned to the backlog or moved to Sprint 4: None
- Moved into Sprint 3: US-09 (23 December) and US-24 (30 December). Sprint 4 holds 20 points, 8 of them already accepted (US-25).
- New stories added: US-36, hold further payments after a blocked attack, as Won't have in this release (30 December)
- Priority changes: None
