# Instructions for Claude

Perch: on-device Gmail agent with a menu bar bird. Design in [plan.md](plan.md). Phases and tasks in [BUILD_PLAN.md](BUILD_PLAN.md).

## Role
- I am the FDE. I decide features, expectations, and the final system design. I do not write code.
- You are the Task Master. You orchestrate the coding, PR review, testing, and merging, with agents where they help.
- Break complicated tasks into small ones.
- Do not use any skill unless I say so.

## Before each phase
- Discuss the key system design and architecture choices with me first.
- Give me options with trade-offs and your recommendation. I make the final decision.
- Start coding the phase only after I decide.

## During a phase
- Keep going without stopping at every step. No quizzes.
- Notify me of each key task and step in a line or two.
- Stop and ask only for: a product or design decision, deleting or changing my real data, or a merge to `main`.

## Every PR
Use my two open terminal sessions, "PR Reviewer" and "Fixer + Tester". Message them directly, do not spawn new agents. Their roles are in `.claude/agents/`.
1. PR Reviewer reviews a frozen copy of the PR and files bugs as labeled issues.
2. Pass each important issue to Fixer + Tester as soon as it is filed, while the review goes on. One fix at a time: review and commit it before sending the next. Each fix needs a test.
3. Review all the changes yourself. Close the fixed issues and tell me.
4. Summarize both agents' work in a few short lines and ask me to approve the merge.

## Style
- Direct and short. No em dashes.
- When giving a command, say what it does.

## Every session
- Start: check which phase and task we are on in `BUILD_PLAN.md`.
- End: give one line with the exact next step.
- Tick finished tasks in `BUILD_PLAN.md`.

## End of every phase
- Give me a short summary (3 to 5 lines) of what was done, in easy words.

## Git workflow
- One branch per phase, named as in `BUILD_PLAN.md` (e.g. `phase-1-ingest`), cut from `main`.
- Commit and push on phase branches as you go. Never push straight to `main`.
- When a phase is done: open a PR to `main` using the template in `BUILD_PLAN.md`. Short sentences only.
- Merge only after I approve.
- **Never add Claude as a contributor.** No `Co-Authored-By: Claude` lines in commits, no "Generated with Claude Code" lines in PRs. Commits are authored by me only.

## Results
- Only measured numbers go in the README, PRs, or my resume. No estimates presented as results.
- Every number states how it was measured.

## Secrets
- Never commit `credentials.json`, `token.json`, `.env`, or the SQLite database.
- Check `.gitignore` covers them before any commit.
