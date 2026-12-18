# Perch: Plan

**Perch** is a little bird that perches on my Mac's menu bar and watches my inbox. It's a private, on-device agent. It watches my Gmail all the time, classifies every email with a small local model, tracks my job applications (linked to my Gojobs project), scores importance, flags scams, and shows everything through a cute menu bar mascot. No email ever leaves the laptop.

Machine: M3 MacBook, 16 GB RAM.

## Rules for Claude Code (read first)

- **Roles:** I am the FDE. I decide features and design. Claude orchestrates the coding, review, testing, and merging. Details in [CLAUDE.md](CLAUDE.md).
- **Every session ends with one line:** the exact next step.
- **Only measured numbers** go in the README or my resume. No estimates presented as results.
- **Direct and short.** No em dashes. When giving a command, say what it does.
- Never commit secrets: `credentials.json`, `token.json`, `.env`, the SQLite database. Add them to `.gitignore` on day one.

## Architecture

```
Gmail API ──poll History API every 30-60s──▶ Python daemon (launchd)
                                               │
                                               ├─ SQLite: raw emails, sync state, labels
                                               ├─ Local engine: Qwen 3.5 0.8B / 2B (own generate loop + KV cache)
                                               ├─ Classifier → category + fields (JSON)
                                               ├─ Importance model + scam detector
                                               ├─ Job tracker + Gojobs bridge
                                               └─ Local API on localhost
                                                        │
                              SwiftUI menu bar app (mascot, panel, notifications)
```

The daemon is the brain. The menu bar app is a thin face. A UI crash never stops monitoring.

## Model

- Main: **Qwen 3.5 2B** (about 4 GB in bf16). Best JSON reliability for its size in recent CPU tests.
- Dev and comparison: **Qwen 3.5 0.8B**. Faster to iterate with, and a possible draft model for speculative decoding later.
- Reference baseline: **llama.cpp** on the same Mac (CPU and Metal).
- Backends to measure: PyTorch CPU vs PyTorch MPS. Watch for ops silently falling back to CPU on MPS.

## Categories (one per email)

- Job: application received, OA/assessment, interview, rejection, offer, recruiter outreach
- General: personal, school (USF), receipts and bills, newsletters and promos, other

Plus two scores on every email: **importance** (0 to 1) and **scam flag**.

Extracted fields for job emails: company, role, deadline (if any), next action.

## Build layers

Each layer ships with its numbers before the next one starts.

### Layer 1: Ingest
- Google Cloud project, Gmail API on, OAuth client type "Desktop app", scope `gmail.readonly`.
- Gotcha: in "Testing" publishing status, refresh tokens expire after 7 days. Plan re-auth handling now.
- Backfill: list message IDs, then fetch details in batches (Gmail rate-limits per user).
- Sync **Sent** mail too, linked by thread (needed for "did I reply?").
- Polling daemon using `historyId`; resume after sleep; full resync if history is too old.
- Run as a `launchd` service (starts at login, restarts on crash).
- **I design the SQLite schema myself**, then get it reviewed. It must support: sync state, raw emails, threads, sent mail, and model outputs stored separately from raw data with a model version.
- Metrics: backfill time, emails synced, missed emails (should be 0).

### Layer 2: Local engine
- **Decided 2026-12-18:** build our own PyTorch engine, compare it with llama.cpp, and ship the winner. Both sit behind one interface.
- **Decided 2026-12-18:** load the model when mail arrives, unload it after a few quiet minutes.
- Model size (0.8B or 2B) is picked later from measured speed and accuracy.
- Qwen 3.5 is a hybrid: 18 of 24 layers use linear attention, 6 use full attention. The cache must hold both kinds of state.
- Load Qwen with Hugging Face weights. Time `generate()` as the baseline.
- Write our own greedy generate loop (no cache), then add a KV cache.
- Metrics: tok/s, time to first token, RAM. CPU vs MPS vs llama.cpp. 0.8B vs 2B.

### Layer 3: Classifier
- Prompt that returns JSON (category + fields). Parser plus validation and retry on bad JSON.
- Hand-label about 200 emails as the eval set. Never tune prompts on the eval set itself.
- Metrics: accuracy per category, JSON validity rate, 0.8B vs 2B.

### Layer 4: Batching and quantization
- Batch the backfill: padding, attention masks, then batching that lets requests join and leave.
- int8 / int4 quantization.
- Metrics: emails/sec naive vs batched vs quantized, and accuracy change from quantization.

### Layer 5: Job tracker, Gojobs bridge, alerts
- One record per application with a status timeline.
- Match Gmail threads to Gojobs postings by company and role.
- Alerts: OA due, interview scheduled, ghosted for 14 days. Slack (existing) and Mac notifications.
- Metric: email-to-alert latency (polling wait + model time + alert time).

### Layer 6: Importance model (ML)
- Labels from my own behavior: replied, starred, opened fast = important; archived unread = not.
- Small model (logistic regression or gradient boosting) on features of sender, thread, category, etc.
- Metric: precision on the following week's mail (time-based split, no leakage).

### Layer 7: Scam detector (ML)
- Signals: sender domain vs claimed company, payment / equipment / gift card language, urgency, model judgment.
- Labeled set of real vs scam job emails.
- Metrics: precision and recall.

### Layer 8: Menu bar app
- SwiftUI `MenuBarExtra`. Perch the bird's states: sleeping, reading, waving (important), alarmed (scam), calendar (deadline).
- Drop-down panel: important today, job pipeline, deadlines, scam warnings.
- Talks to the daemon's localhost API.
- Metric: daemon idle CPU and RAM over a full day.

### Stretch
- Morning digest to Slack.
- Reply drafts in my voice (needs compose scope; drafts only, never auto-send).
- Speculative decoding (0.8B drafts, 2B verifies).

## Results table (fill only with measured numbers)

| Metric | Value | How measured |
|---|---|---|
| Backfill time | | |
| Engine tok/s (CPU / MPS / llama.cpp) | | |
| Classifier accuracy (0.8B / 2B) | | |
| Emails/sec (naive / batched / quantized) | | |
| Email-to-alert latency | | |
| Importance precision | | |
| Scam precision / recall | | |
| Daemon idle CPU / RAM | | |

## Where I am now

Planning is done. Start Layer 1.

**First step:** sketch the SQLite tables (names, columns, keys) and explain why polling with `historyId` beats re-listing the newest 50 emails every minute. Get both reviewed before writing code.
