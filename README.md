# Perch

A little bird that perches on your Mac's menu bar and watches your inbox.

Perch is a private, on-device email agent. It syncs Gmail, classifies every email with a small local language model, tracks job applications, scores importance, and flags scams. No email ever leaves the laptop.

## How it works

```
Gmail API ──poll every 30-60s──▶ Python daemon (launchd)
                                   ├─ SQLite: emails, threads, sync state
                                   ├─ Local model: Qwen 3.5 (0.8B / 2B)
                                   ├─ Classifier, importance, scam detector
                                   ├─ Job tracker
                                   └─ Localhost API
                                            │
                                SwiftUI menu bar app
```

The daemon does the work. The menu bar app only displays it, so a UI crash never stops monitoring.

## Features (planned)

- Category for every email: job updates (applied, OA, interview, rejection, offer, recruiter) and general (personal, school, receipts, newsletters, other)
- Importance score learned from your own behavior
- Scam flag for suspicious job emails
- Job pipeline with alerts for deadlines, interviews, and ghosting
- Menu bar bird that reacts: sleeping, reading, waving, alarmed

## Stack

Python, SQLite, Gmail API, PyTorch, Hugging Face, llama.cpp (baseline), SwiftUI.

Target machine: M3 MacBook, 16 GB RAM.

## Status

Phase 1: Ingest. See [BUILD_PLAN.md](BUILD_PLAN.md) for all phases.

## Results

Filled in only with measured numbers as each phase ships.

| Metric | Value | How measured |
|---|---|---|
| Backfill time | Not measured yet | Needs one uninterrupted run from an empty database |
| Emails synced | 42,356 | `perch status` on 2026-12-18, mail since 2024-01-01, no spam or trash listed |
| Missed emails | 0 of 42,355 | `perch verify` on 2026-12-18: Gmail message ids compared with the database |
| Engine tok/s (CPU / MPS / llama.cpp) | | |
| Classifier accuracy (0.8B / 2B) | | |
| Emails/sec (naive / batched / quantized) | | |
| Email-to-alert latency | | |
| Importance precision | | |
| Scam precision / recall | | |
| Daemon idle CPU / RAM | | |

## Docs

- [plan.md](plan.md): full design
- [BUILD_PLAN.md](BUILD_PLAN.md): phases, branches, tasks
- [CLAUDE.md](CLAUDE.md): how Claude works on this repo
