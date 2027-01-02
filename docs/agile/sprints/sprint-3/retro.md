# Sprint 3 retrospective

**Date:** 3 January 2027  
**Attendees:** Olusanya Mafe / Siyabonga Jali  

## What went well

- All seven planned stories (31 points) were accepted by 23 December, eleven days before the sprint ended. US-09 and US-24 (8 points) came in from Sprint 4, and US-25 (8 points) was finished early as well.
- Siyabonga accepted stories as they were finished, so nothing waited for the review.
- The risky checks came first. US-11a.3 tested what Render's default database user may do before anything was built on it. US-25 began with a short trial, which showed that Vera trusted text written by others inside bank records. That was fixed before any result was measured, so no run had to be repeated.
- From 21 December every merge deployed the public demo and tested it, so we knew at once whether it still worked.

## What did not go well

- Outside limits caught us late. Groq's free plan went from 1,000 requests a day to 100 without our noticing, and the live AgentDojo runs took six days where the old limit would have allowed them in one. We also saw only on 23 December that Render's free database would expire on 19 January, in the week of the final video.
- Some tests depended on the machine or on each other. A readiness test failed in CI because the runner was slow, and that stopped a deployment (PR #303). The first quarantine commit failed the Compose check because the scenarios shared one stack (PR #237).
- From 21 to 25 December CI tested the bank policy with OPA 1.22.4 while the stack ran 1.23.3 (PR #254, fixed in PR #312). Nothing broke, but it could have.
- Dependabot opened a pull request for each service, and each failed because it changed one service only. Changing its settings took two pull requests (#285 and #291).

## What we will change in Sprint 4 (one or two items)

| Improvement | Owner | How we will know it worked |
|---|---|---|
| Check the limits and expiry dates of every outside service a story uses before the story starts, and write them in the planning notes | Olusanya Mafe | No Sprint 4 task waits on a limit that is missing from the planning notes |
| No test measures real time unless time is what it tests, and CI runs the versions the stack runs | Olusanya Mafe | No CI run in Sprint 4 fails because of timing or a version difference |

Follow-up on last sprint's improvements:

- Keep review to the Product Owner's paths, as in PR #196: Done. Of the 43 pull requests merged from planning to 30 December, 11 changed a Product Owner path, and each was approved and merged within one working day. The other 32 needed no approval, and each was merged within two hours of its last commit.
