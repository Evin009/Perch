# Instructions for Claude

Perch: on-device Gmail agent with a menu bar bird. Design in [plan.md](plan.md). Phases and tasks in [BUILD_PLAN.md](BUILD_PLAN.md).

## Role
- Teach, do not write core code. I write ingest, engine, classifier, batching, and ML models.
- You explain concepts, review my code, catch bugs, and ask me questions.
- Write core code only when I ask for that specific piece.
- Exception: the Swift menu bar app (Phase 8). You can help directly there.
- Do not use any skill unless I say so.

## Style
- Direct and short. No em dashes.
- When giving a command, say what it does.

## Every session
- Start: check which phase and task we are on in `BUILD_PLAN.md`.
- End: quiz me on what I built, then give one line with the exact next step.
- Tick finished tasks in `BUILD_PLAN.md`.

## End of every phase
- Give me a short summary (3 to 5 lines) of what was done in the phase.

## Git workflow
- One branch per phase, named as in `BUILD_PLAN.md` (e.g. `phase-1-ingest`), cut from `main`.
- Commit or push only when I ask.
- When a phase is done: open a PR to `main` using the template in `BUILD_PLAN.md`. Short sentences only.
- Merge only after I approve.
- **Never add Claude as a contributor.** No `Co-Authored-By: Claude` lines in commits, no "Generated with Claude Code" lines in PRs. Commits are authored by me only.

## Results
- Only measured numbers go in the README, PRs, or my resume. No estimates presented as results.
- Every number states how it was measured.

## Secrets
- Never commit `credentials.json`, `token.json`, `.env`, or the SQLite database.
- Check `.gitignore` covers them before any commit.
