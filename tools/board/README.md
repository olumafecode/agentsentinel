# Scrum board setup

`setup_board.py` builds the AgentSentinel Scrum board in GitHub Projects from `backlog.json`, and creates each sprint's tasks at sprint planning.

## One-time setup (about 10 minutes, plus 10 minutes in the browser)

1. Install the GitHub CLI from https://cli.github.com and sign in with the project scope:
   ```
   gh auth login
   gh auth refresh -s project
   ```
2. See what will be created (changes nothing):
   ```
   python tools/board/setup_board.py --repo OWNER/agentsentinel setup --dry-run
   ```
3. Create everything. Add `--create-repo` if the repository does not exist yet, and `--invite-grader` to give quantic-grader access:
   ```
   python tools/board/setup_board.py --repo OWNER/agentsentinel setup --create-repo --invite-grader
   ```
   It pauses one second after each change to stay inside GitHub's rate limits, so it takes about four minutes. If GitHub does slow it down, it waits and retries on its own.
4. In the browser, create the views and turn on the workflows listed in `docs/agile/board-guide.md`.
5. Paste the board link into the README in place of `ADD-BOARD-LINK`.
6. Commit the state file `tools/board/.board-state-OWNER-agentsentinel.json`. It holds the board's IDs (nothing secret) so any teammate can run the planning command.

## What gets created

| Item | Count |
|---|---|
| Labels | 5 item types, FR-01 to FR-20, NFR-01 to NFR-14, UC-01 to UC-12 |
| Milestones | M1 to M7 with due dates |
| Project | Public, linked to the repository, with Status, Priority, Story points and Sprint fields |
| Sprints | Sprint 0 to Sprint 5 and Contingency, with real dates |
| Issues | 10 features, 6 sprint ceremony checklists, 37 user stories (39 since the Sprint 3 refinement), and the Sprint 0 tasks |

## At each sprint planning

```
python tools/board/setup_board.py --repo OWNER/agentsentinel plan-sprint "Sprint 1"
```

This marks that sprint's stories Ready and creates their suggested tasks as sub-issues. To plan a different set of stories, list them: `--stories US-07,US-16`. Then edit, split and assign the tasks on the board.

The sprint's `planning.md` lists the tasks in a table, with `#___` where each issue number goes and the task's owner in the third column:

```
| US-02a | #___ US-02a.1 Rego policies: task-to-tool permissions, bulk export deny, value ranges, refund threshold | Olusanya Mafe | 1 |
```

After `plan-sprint` has run, fill in the numbers and assign the tasks:

```
python tools/board/link_tasks.py --repo OWNER/agentsentinel docs/agile/sprints/sprint-2/planning.md --assign
```

It takes each number from the state file, so nothing is typed by hand. It changes nothing, and assigns nothing, unless every row checks out: the task exists, its title matches `backlog.json`, it sits under its own story, every task of each story is listed once, and the owner is in `docs/agile/working-agreement.md`. Add `--check` to report without changing anything. Commit the updated state file with `planning.md`.

## Re-running and fixing problems

- Every command can be re-run safely. Anything already created is skipped.
- **"lacks the 'project' scope":** run `gh auth refresh -s project`.
- **Rate limit messages:** the script waits and retries. If it stops, run the same command again.
- **Sprint field could not be created:** create an Iteration field named `Sprint` by hand with the dates in `docs/agile/sprint-calendar.md`, then re-run setup to fill in each item's sprint.
- **Status options could not be renamed:** the script falls back to GitHub's Todo, In Progress and Done. Rename them in the project settings to Backlog, Ready, In progress, In review and Done if you want the full flow.

## Changing the plan

The board is the working copy once it exists. `backlog.json` is the baseline the script and the backlog document read. If you change stories in `backlog.json` (for example new acceptance criteria, a new estimate, a split or a new story):

1. Regenerate the backlog documents:
   ```
   python tools/board/build_docs.py
   ```
   This rewrites `docs/agile/product-backlog.md` and `docs/agile/sprint-calendar.md`.
2. Check what the board will get, then apply it, naming every story you changed:
   ```
   python tools/board/setup_board.py --repo OWNER/agentsentinel sync-stories US-22,US-35 --dry-run
   python tools/board/setup_board.py --repo OWNER/agentsentinel sync-stories US-22,US-35
   ```
   A story with an issue gets its title, body and labels rewritten from `backlog.json`, and its priority, story points and sprint updated. A story without one is created in Backlog under its feature. Statuses are left alone, and the features of those stories get their story lists rewritten. Labels you added by hand stay.
3. Commit the state file with the backlog changes, so the next command knows the new issue numbers.

Do not re-run `setup` for this once sprints have been planned: it puts every story it touches back to Backlog, including stories in progress or done.

To split a story and keep its issue for one half, rename its key in the state file first (for example `story:US-23` to `story:US-23a`), then sync both halves.
