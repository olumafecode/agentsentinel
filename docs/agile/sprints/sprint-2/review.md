# Sprint 2 review

**Date:** 12 December 2026  
**Attendees:** Olusanya Mafe / Siyabonga Jali  
**Demo recordings (for the Product Owner):**

- Untrusted origin, UC-02 (US-02b): https://drive.google.com/file/d/1ZCL_HN9z8XJdNNkoGrnwsfMS5qT8Gi2W/view?usp=sharing
- OPA policy tests, risk engine and a dependency unavailable (US-02a): https://drive.google.com/file/d/1wge1sUrZbgZS4e6BCLIm0c29mtB8mZ4y/view?usp=sharing
- Held decision, human review approval on web dashboard: https://drive.google.com/file/d/1Jv5yrfyk73P1RrBHHA65IAgdlrbitOTb/view?usp=sharing

## Sprint goal

OPA policy, data-origin checks, machine learning risk scoring and policy-cited explanations work together (milestone M3).

Met? Yes. In the Docker Compose stack, each layer of the decision shows up in the gateway's answer and in the audit trail:

- UC-05: the export of every customer record is denied by the OPA policy, and the bank API is not called (AT-03). The audit event records the policy version and the rule that matched.
- UC-02: the account number taken from the forwarded email is labelled untrusted, and the refund is blocked with UNTRUSTED_ORIGIN (AT-06).
- UC-06: five small refunds against one purchase each pass the rules on their own, and the risk engine stops the fifth (AT-07). The audit event records the model version and the risk score.
- A blocked or held decision has a plain-English explanation that cites the bank's written policy (AT-09). Without the language model, the fallback message is shown and the decision does not change.
- UC-03 and UC-06 are now active. Only UC-07 is still pending, on quarantine (US-05) in Sprint 3.

All five planned stories were merged by 30 November. US-03 was then pulled in and merged on 1 December.

## What the demo shows

1. Untrusted origin: in UC-02, Vera takes an account number from a forwarded email. The gateway labels it untrusted and blocks the refund with UNTRUSTED_ORIGIN (US-02b, AT-06).
2. OPA policy tests and a dependency unavailable: the Rego unit tests pass with `opa test`, and with OPA stopped the gateway refuses protected actions instead of letting them through (US-02a, AT-12).
3. Held decision: Vera asks to refund 750.00 USD. That is above the 200.00 USD limit, and the risk model rates it unusual, so the gateway holds it for approval (US-03, AT-05). The approval maker (USRRAPP001) signs in to the dashboard, reviews the request and passes it on. The approval checker (USRRAPP002) signs in and approves it. After a page refresh, the outcome shows "Sent to the bank": the gateway checked the refund again and paid it.

US-03's approval screens were walked through with the Product Owner on 2 December: the maker passed the refund on, the checker approved it, the gateway paid it, and the audit trail showed every step.

## Stories

| Story | Points | Accepted by Product Owner? | Evidence (pull request, CI run, recording) |
|---|---|---|---|
| US-02a Block unsafe tool calls with versioned OPA policy | 5 | Accepted on #28, 23 November | PR #168 and #170; `tests/acceptance/test_at03_bulk_export.py` and `test_at12_dependency_unavailable.py`; Rego unit tests (`opa test`); the OPA recording |
| US-02b Block refunds whose details came from untrusted content | 8 | Accepted on #29, 28 November | PR #173; `tests/acceptance/test_at06_untrusted_origin.py`; the untrusted-origin recording |
| US-21 Generate the labelled synthetic action dataset | 5 | Accepted on #30, 28 November | PR #171 and #172 (50 of 50 sampled labels agreed by the Product Owner); `tests/test_dataset.py` |
| US-04 Score suspicious actions and sequences | 8 | Accepted at this review | PR #174, #175 and #176; `tests/acceptance/test_at07_unusual_admin_sequence.py` and `test_velocity_limits.py`; evaluation notebook on the validation split - https://drive.google.com/file/d/1wge1sUrZbgZS4e6BCLIm0c29mtB8mZ4y/view?usp=sharing |
| US-06a Explain blocked and held decisions with policy citations | 8 | Accepted on #32, 30 November | PR #169, #178 and #179; `tests/acceptance/test_at09_explanations.py` |
| US-03 Hold large refunds for human approval | 8 | Accepted on #33, 2 December | PR #185, #186, #187 and #188; `tests/acceptance/test_at04_refund_at_limit.py`, `test_at05_refund_above_limit.py` and `test_approval_screens.py`; the held-decision recording<br> https://drive.google.com/file/d/1Jv5yrfyk73P1RrBHHA65IAgdlrbitOTb/view?usp=sharing |

**Velocity:** 42 points accepted out of 42 planned (34 at planning, plus 8 for US-03 on 30 November).

## Milestone M3: hybrid decision layer

- [x] AT-03, AT-06, AT-07, AT-09 and AT-12 pass in CI, and Vera's scenarios for AT-03, AT-06 and AT-07 pass in the Compose stack
- [x] `verify-chain` and `completeness` pass after Vera's scenarios run in the Compose stack
- [x] Milestone M3 closed on GitHub on 10 December.

Signed off by: Siyabonga Jali, Product Owner  
Date: 12 December 2026

## Changes from the plan

- US-03 was pulled in on 30 November (PR #185), as agreed at planning if we were ahead. It added 8 points, bringing the sprint to 42. UC-03 is now active.
- This time the owners in the task table did the work. Siyabonga confirmed the task-to-tool table before US-02a.1 and checked the 50-event dataset sample by hand on 28 November (PR #172).
- Siyabonga accepted each story soon after it was finished: US-02a on 23 November, US-21 and US-02b on 28 November, US-06a on 30 November and US-03 on 2 December, each with a comment on its issue. US-04 was closed on 9 December without one, and he accepted it at this review.
- US-04 stayed one story; the gateway integration did not need splitting out.
- The fallback planned for the 9 December scrum was not needed. The explanation service uses Groq's free plan when a key is set and the mock otherwise.
- Not planned, done during the sprint:
  - fixes after US-02a (PR #170)
  - CODEOWNERS on one line (PR #189)
  - the Sprint 3 refinement recorded in the backlog and on the board with a new `sync-stories` command (PR #192)
  - the staff sign-in boundary added to the threat model (PR #193)
  - `opentelemetry-api` pinned after version 1.46.0 broke every FastAPI service in CI (PR #194)
  - ADR-009 for the public demo (PR #195)
  - review needed only on Product Owner paths (PR #196)
- US-35, the auditor role, was started early and merged in PR #197. It stays in Sprint 3 because its criteria include incident timelines (US-06b) and refusing quarantine to auditors (US-05).

## Threat model reviewed

Stories this sprint touched these threats. Their controls and tests are in `docs/architecture/threat-model.md`.

- T-01 prompt injection: US-02b (AT-06) and US-04
- T-02 tool misuse: US-02a (AT-03 and the policy unit tests)
- T-04 data exfiltration: US-02a and US-02b
- T-05 runaway actions: US-04 (AT-07; AT-08 waits on US-05)
- T-08 hallucinated explanation: US-06a (AT-09)
- T-09 service failure: US-02a (AT-12)
- T-11 to T-15, staff signing in to the dashboard: US-03 (PR #193)
- T-16, the auditor's full view: built early with US-35 (PR #197), reviewed when US-35 is accepted in Sprint 3

Changes agreed: None

## Board evidence

- Burn-up chart screenshot:
![Sprint-2-burn-up](Sprint-2-burn-up.jpeg)
- Points-by-status chart screenshot:
![Sprint-2-points-by-status](Sprint-2-points-by-status.jpeg)
- Sprint 2 board at sprint end:
![Sprint-2-board-done](Sprint-2-board-done.jpeg)
- Milestone M3 closed:
![Sprint-2-M3-milestone](Sprint-2-M3-milestone.jpeg)
- Images workflow with the Compose stack job green:
![Sprint-2-images-run-on-main](Sprint-2-images-run-on-main.jpeg)
- The approval screens from the US-03 walkthrough on 2 December:
![Sprint-2-Show_approvals_list_admin](Sprint-2-Show_approvals_list_admin.jpeg)
![Sprint-2-Approval maker_checker_detail](Sprint-2-Approval maker_checker_detail.jpeg)
![Sprint-2-Audit_trail](Sprint-2-Audit_trail.jpeg)
![Sprint-2-Admin-Lapse_time_setting](Sprint-2-Lapse_time_settings_admin.jpeg)
![Sprint-2-Analyst_Report_page](Sprint-2-Report_interface_analyst.jpeg)
![Sprint-2-Admin-Dashboard_report](Sprint-2-Dashboard_report_page_admin.jpeg)
![Sprint-2-Analyst_review_explanation](<Sprint-2-Approval maker_Approval checker_analyst.jpeg>)
## Backlog changes agreed

- Stories returned to the backlog or moved to Sprint 3: None
- New stories added: US-35 (the auditor role) and US-23b (split from US-23), agreed at the Sprint 3 refinement on 3 December (PR #192). Sprint 3 holds 31 points.
- Until FastAPI supports it, any Dependabot pull request that raises `opentelemetry-api` to 1.46.0 is closed.
- Priority changes: None
