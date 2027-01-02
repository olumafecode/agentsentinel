# Sprint 3 retrospective

**Date:** 3 January 2027  
**Attendees:** Olusanya Mafe / Siyabonga Jali  

## What went well

- All seven planned stories (31 points) were accepted by 23 December, eleven days before the sprint ended. US-09 and US-24 (8 points) came in from Sprint 4, and US-25 (8 points) was finished early as well.
- Siyabonga accepted stories as they were finished, so nothing waited for the review.
- The risky checks came first. US-11a.3 tested what Render's default database user may do before anything was built on it. US-25 began with a short trial, which showed that Vera trusted text written by others inside bank records. That was fixed before any result was measured, so no run had to be repeated.
- From 21 December every merge deployed the public demo and tested it, so we knew at once whether it still worked.

## What did not go well

- We did not keep our own review rule. Eleven pull requests changed a Product Owner path, nine with an ADR and two with the backlog, and all were merged without an approval from Siyabonga on GitHub (#233, #240, #249, #253, #258, #269, #296, #302, #305, #312 and #317). `.github/CODEOWNERS` said that the ruleset on `main` required one, but when we checked on 1 January that setting was off, so GitHub never asked. Our scrum entries also said he had approved them, without anyone checking. We have corrected those.
- Outside limits caught us late. Groq's free plan went from 1,000 requests a day to 100 without our noticing, and the live AgentDojo runs took six days where the old limit would have allowed them in one. We also saw only on 23 December that Render's free database would expire on 19 January, in the week of the final video.
- Some tests depended on the machine or on each other. A readiness test failed in CI because the runner was slow, and that stopped a deployment (PR #303). The first quarantine commit failed the Compose check because the scenarios shared one stack (PR #237).
- From 21 to 25 December CI tested the bank policy with OPA 1.22.4 while the stack ran 1.23.3 (PR #254, fixed in PR #312). Nothing broke, but it could have.
- Dependabot opened a pull request for each service, and each failed because it changed one service only. Changing its settings took two pull requests (#285 and #291).

## What we will change in Sprint 4 (one or two items)

| Improvement | Owner | How we will know it worked |
|---|---|---|
| No pull request on a Product Owner path is merged without the other Code Owner's approval on GitHub. "Require review from Code Owners" is now on in the ruleset, and an approval in chat or at a meeting does not count | Olusanya Mafe (the ruleset), Siyabonga Jali (the reviews, within one working day) | Every Sprint 4 pull request that changes such a path shows an approval on GitHub from before it was merged |
| Check the limits and expiry dates of every outside service a story uses before the story starts, and write them in the planning notes | Olusanya Mafe | No Sprint 4 task waits on a limit that is missing from the planning notes |

Follow-up on last sprint's improvements:

- Keep review to the Product Owner's paths, as in PR #196: partly done. Of the 43 pull requests merged from planning to 30 December, 32 needed no approval, and each was merged within two hours of its last commit. None of the 11 that changed a Product Owner path has an approval on GitHub.

Actions (owner, due):

- Siyabonga Jali: read the eleven pull requests and comment on each, as a review after the merge, by the 6 January scrum. If he disagrees with a decision, we record the change in a new ADR
- Olusanya Mafe: before a scrum entry says that something was approved, check it on GitHub, from now on
