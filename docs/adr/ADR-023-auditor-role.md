# ADR-023: The auditor role: every record in full, without an administrator's rights

| | |
|---|---|
| Status | Accepted |
| Date | 2026-12-06 |
| Deciders | Product Owner, Scrum Master, Code Owners |
| Requirements | FR-14, FR-15; NFR-06 |
| Stories | US-35 (#190) |

## Context

ADR-020 gave the approval service four roles. Only the administrator saw account, transaction and dispute numbers in full, the staff list and the change log, and ADR-022 gave only the administrator the audit trail page. Anyone reviewing the records therefore had to sign in as an administrator, and with that account they could also create staff, change roles and disable accounts. The person checking the records could change who may act on them.

At the Sprint 3 refinement on 3 December 2026 the Product Owner and the Scrum Master settled a fifth role (US-35):

- One seeded auditor, `USRAUDIT001`.
- The auditor sees everything an administrator sees: every request and its decisions, the audit trail, the change log, the staff list and the reports, with the numbers in full. Incident timelines (US-06b) are added to that list when they are built.
- The auditor may change the lapse time.
- The auditor may not create staff, change anyone's roles, enable or disable an account, decide a held action, or quarantine or release an agent (US-05).

## Decision

- **A fifth role, `auditor`.** It is added to `StaffRole` in the shared contracts and in the synthetic schema, which becomes version 1.2.0. One person may now hold up to five roles. Migration `002_auditor_role.sql` widens the check on `approvals.staff.roles` to allow it; nothing else in the schema changes.
- **What each role may do.** ADR-020's table gains a column:

  | | Approval maker | Approval checker | Analyst | Administrator | Auditor |
  |---|---|---|---|---|---|
  | See requests, who each waits for, and the lapse time | Yes | Yes | Yes | Yes | Yes |
  | Review a held refund | Yes | | | | |
  | Approve or reject | | Yes | | | |
  | Download the CSV report | | | Yes | Yes | Yes |
  | Account, transaction and dispute numbers in full | | | | Yes | Yes |
  | Read the staff list, the change log and the audit trail | | | | Yes | Yes |
  | Set the lapse time | | | | Yes | Yes |
  | Create staff, change roles, disable or enable accounts | | | | Yes | |

- **The approval service decides.** `access.py` names each permission once (`REPORT_ROLES`, `RECORD_ROLES`, `FULL_NUMBER_ROLES`, `LAPSE_ROLES`, `ADMIN_ROLES`), and every endpoint checks the one it needs. The dashboard mirrors the same lists to show the right menu and pages, but a page shown by mistake would still be refused by the approval service. The audit trail page, read through `audit_reader`, is open to administrators and auditors.
- **The auditor's changes are logged like an administrator's.** A lapse time set by an auditor goes into `admin_changes` with their staff ID, in the same transaction, and `ApprovalSettings.updated_by` names them. The table keeps its name and shape. The Refund Authorization Policy, version 1.3, says in RAP-4.4 that an administrator or an auditor may set the shorter time.
- **Seeding.** `USRAUDIT001` (Skyler Grant, an invented name) is seeded like the other four, with its first password from `STAFF_PASSWORD_USRAUDIT001`. An existing `.env` gets the setting from `py tools/dev/make_env.py --update`, and an existing database gets migration 002 and the new member of staff the next time `approval-setup` runs. An administrator gives or removes the auditor role like any other; an auditor cannot change their own roles.
- **Later stories keep the rule.** US-06b opens its incident timelines to auditors, and US-05 refuses quarantine and release to them. Both add tests for the auditor.

## Alternatives considered

| Alternative | Outcome |
|---|---|
| Keep reviewing with the administrator account | Rejected. It is the problem the story removes: the reviewer could change staff and roles. |
| A read-only flag on the administrator role | Rejected. Every check would have to ask two questions. A separate role works the way every other permission already does. |
| Leave the lapse time to administrators | Rejected by the Product Owner on 3 December 2026. The auditor may change it; the change is logged under their staff ID and applies only to actions held afterwards. |
| Mask numbers for the auditor as well | Rejected. The auditor reconstructs what happened and must match account and transaction numbers against the bank's records (US-35, criterion 1). |
| Make the auditor role one a person must hold alone | Not now. Roles combine freely everywhere else, and an administrator decides who holds which. The staff list and the change log show the auditor every role and every change. The threat model records this as a limit. |

## Consequences

What we gain:

- Reviews no longer need the administrator account, and the person checking the records cannot change who may act on them.
- Every refusal comes from the same place as before, the approval service, and the tests cover each one the story names.

What it costs:

- One more account sees every number in full. It is protected like every staff account (T-11), and the new threat T-16 covers its misuse.
- An auditor can set the lapse time as low as one minute, so held actions would lapse before anyone decides them. A lapsed action is stopped, never paid, and the change log names who set the time.
- An existing `.env` needs `make_env.py --update`, because Docker Compose will not start the approval setup without `STAFF_PASSWORD_USRAUDIT001`.
- US-05 and US-06b must include the auditor in their role checks, and their Definition of Done includes those tests.
