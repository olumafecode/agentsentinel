# Sprint 2 retrospective

**Date:** 12 December 2026  
**Attendees:** Olusanya Mafe / Siyabonga Jali  

## What went well

- All five planned stories (34 points) were merged by 30 November, so US-03 (8 points) came in early and was merged on 1 December.
- The owners in the task table did the work, which Sprint 1's two-track plan did not manage.
- The Product Owner's checks came before the work that depended on them. The task-to-tool table was confirmed before US-02a.1. The dataset sample was agreed, 50 labels out of 50, before the model was trained. The test set was frozen with checksums before any tuning.
- Decisions were written down as they were made, in ADR-015 to ADR-022, with ADR-009 and ADR-023 at the end of the sprint.
- The Sprint 3 refinement went onto the board through a new `sync-stories` command. Re-running `setup` would have reset every story's status.
- Siyabonga accepted five of the six stories as each was finished, with a comment on its issue, so the review did not have to accept everything at once.

## What did not go well

- Reviews across our time zones held up merges. Each pull request waited for the other person's approval, even when it changed only code. We changed this on 6 December (PR #196), before this retrospective, and record it below.
- A dependency release broke CI for every FastAPI service on 4 December: FastAPI fails with `opentelemetry-api` 1.46.0. GitHub's summary of the failure blamed the PostgreSQL permission tests, which fail on purpose, instead of the real cause. PR #194 pinned the package the same day.
- Two failures came from our own tests: a board test in PR #192 read the live board state file, and a dashboard test hard-coded a path with forward slashes, which failed on Windows. Both were caught before merge.

## Change to the Definition of Done

From PR #196 (6 December), a pull request needs the other Code Owner's approval only when it changes a path listed in `.github/CODEOWNERS`: the bank's policy documents, the requirements, the ADRs, the backlog, and our working agreement, Definition of Done and CODEOWNERS file. Every other pull request merges once CI is green. We agreed it before this retrospective because review waits were holding up merges, and the Definition of Done asks for the change to be noted here.

## What we will change in Sprint 3 (one or two items)

| Improvement | Owner | How we will know it worked |
|---|---|---|
| Keep review to the Product Owner's paths, as in PR #196 | Olusanya Mafe | Code pull requests merge the day CI turns green, and pull requests on Product Owner paths are approved within one working day |

Follow-up on last sprint's improvements:

- Merge only when every check is green, and make **stack (Docker Compose)** a required check on `main`: Partly. No pull request was merged with a red check, but stack (Docker Compose) only became a required check on 8 December. From Sprint 3, a red stack job blocks the merge.
- Close a story only after the Product Owner accepts it, with a closing comment that says so: Partly. Five of the six stories were closed with Siyabonga's acceptance comment. US-04 (#31) was closed on 9 December without one; he accepted it at this review and commented on #31.
