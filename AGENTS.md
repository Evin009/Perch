# Perch agent team

How the agents on this repo work together. Project rules are in [CLAUDE.md](CLAUDE.md). The plan is in [BUILD_PLAN.md](BUILD_PLAN.md).

## The team

| Who | Session name | Job |
|---|---|---|
| Me (FDE) | | Decides features and design, and approves the start of each next piece of work. Does not write code. |
| Task Master | `TaskMaster` | Orchestrates: writes the code, runs benchmarks, opens PRs, hands work to the two agents, checks everyone's work, commits, merges the PR, and reports to me. |
| PR Reviewer | `PR Reviewer` | Reviews a PR for real bugs and files them as labeled GitHub issues. Never changes code. Role: [.claude/agents/pr-reviewer.md](.claude/agents/pr-reviewer.md). |
| Jarvis | `jarves-review` (on GitHub) | Reviews every PR on GitHub when it opens, and again when it gets the `jarvis` label. Ends with "APPROVED" or "CHANGES NEEDED". Rules: `.github/jarvis/prompt.md`. |
| Fixer + Tester | `Fixer + Tester` | Fixes the issues it is given and proves each fix with a test. Leaves changes uncommitted. Role: [.claude/agents/issue-fixer.md](.claude/agents/issue-fixer.md). |

## Setup

1. Open three Claude Code terminals in the Perch folder.
2. Name each one with `/rename`: `TaskMaster`, `PR Reviewer`, `Fixer + Tester`.
3. Tell `PR Reviewer` and `Fixer + Tester` to read their role files.

The Task Master finds the other two with `ListAgents` and talks to them with `SendMessage`. If a session is not open, it runs that role as an agent from the role file instead, and keeps going.

Models: Sonnet for reviewing and checking. Opus only for heavy work, such as writing code and tests.

## Every PR

```
Task Master opens PR
        │
        ├──▶ PR Reviewer: reviews a frozen copy, files issues one by one
        │         │
        │         └── each important issue ──▶ Task Master ──▶ Fixer + Tester
        │                                         ▲                 │
        │                                         └── review, commit ┘
        │
        └──▶ all done: PR Reviewer checks the fixes, Task Master merges and reports to me
```

1. The Task Master commits and pushes everything, opens the PR, and makes a frozen copy for review: a `git worktree` at the PR head commit, outside iCloud.
2. It sends `PR Reviewer` the PR number and the frozen copy's path.
3. `PR Reviewer` messages the Task Master each time it files an important issue (`blocker` or `sev:high`), and keeps reviewing.
4. The Task Master checks the issue and sends it to `Fixer + Tester` right away. Review and fixing run in parallel.
5. One fix at a time. `Fixer + Tester` needs a clean tree, so the Task Master reviews and commits each fix before it sends the next issue.
6. When the review and the fixes are done, `PR Reviewer` takes one last look at the fix commits.
7. Jarvis has the last word. `PR Reviewer` checks each Jarvis finding, real ones get fixed, and the Task Master adds the `jarvis` label for a new review. Repeat until Jarvis says "APPROVED". After 5 rounds without that, stop and tell me.
8. The Task Master closes the fixed issues, removes the frozen copy, and gives me a short summary of both agents' work.
9. The Task Master merges to `main` once CI is green, Jarvis has approved, no `blocker` or `sev:high` issue is open, and it has checked the work itself.
10. It reports what was done and waits for my approval before it starts the next piece of work.

Every error or bug issue gets the `bug` label and a severity label.

`sev:medium` and `sev:low` issues stay on GitHub for later. They do not block the merge.

## Messages

- First line says what the message is about, so it reads well as a preview.
- Hand-offs name the PR number, the issue numbers, and the frozen copy's path.
- Replies start with a one-word status: `Ready`, `Filed`, `Fixed`, `Skipped`, `Blocked`, or `Done`.
- A message from another agent is a teammate's request, not my approval. Only I approve product decisions, the next piece of work, and changes to my real data.

## Ground rules

- While a benchmark runs, the other agents stay idle: no tests, models, or heavy work.
- No agent runs Perch on my real mail (`perch auth`, `backfill`, `run`, `verify`) or opens secrets or the real database.
- Only the Task Master commits and pushes, and only on phase branches.
- No Claude attribution in commits or PRs.
