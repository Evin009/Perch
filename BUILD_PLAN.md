# Perch Build Plan

Perch is a private, on-device agent. It watches Gmail, classifies each email with a small local model, tracks job applications, and shows results through a menu bar bird. No email leaves the laptop.

Full design: [plan.md](plan.md).

## How we work

- One branch per phase, cut from `main`.
- Each phase ends with its measured numbers.
- Open a PR when the phase is done. Merge into `main`, then start the next phase.
- PR description: short sentences. What we built, what we measured, what is next.

```
main ── phase-1-ingest ── PR ── merge ── phase-2-engine ── PR ── merge ── ...
```

## Phases

### Phase 0: Setup
Branch: `phase-0-setup`
- [x] `.gitignore` for secrets, database, model weights
- [x] Python project layout and virtual env
- [x] `CLAUDE.md` and this plan committed

### Phase 1: Ingest
Branch: `phase-1-ingest`
- [x] 1.1 SQLite schema: sync state, emails, threads, sent mail, model outputs (versioned)
- [x] 1.2 Gmail OAuth (Desktop app, `gmail.readonly`), handle 7 day token expiry
- [x] 1.3 Backfill: list IDs, fetch in batches, respect rate limits
- [ ] 1.4 Sync Sent mail, link by thread
- [ ] 1.5 Polling with `historyId`, resume after sleep, full resync fallback
- [ ] 1.6 Run as a `launchd` service

Measure: backfill time, emails synced, missed emails.

### Phase 2: Local engine
Branch: `phase-2-engine`
- [ ] 2.1 Load Qwen 3.5 (0.8B, 2B), time `generate()` as baseline
- [ ] 2.2 Own greedy generate loop, no cache
- [ ] 2.3 Add KV cache
- [ ] 2.4 Compare CPU, MPS, llama.cpp

Measure: tok/s, time to first token, RAM.

### Phase 3: Classifier
Branch: `phase-3-classifier`
- [ ] 3.1 Prompt that returns JSON (category and fields)
- [ ] 3.2 Parser, validation, retry on bad JSON
- [ ] 3.3 Hand-label about 200 emails as eval set
- [ ] 3.4 Run eval on 0.8B and 2B

Measure: accuracy per category, JSON validity rate.

### Phase 4: Batching and quantization
Branch: `phase-4-batching`
- [ ] 4.1 Static batching with padding and attention masks
- [ ] 4.2 Continuous batching (requests join and leave)
- [ ] 4.3 int8 and int4 quantization

Measure: emails/sec (naive, batched, quantized), accuracy change.

### Phase 5: Job tracker and alerts
Branch: `phase-5-jobs`
- [ ] 5.1 Application record with status timeline
- [ ] 5.2 Match threads to Gojobs postings by company and role
- [ ] 5.3 Alerts: OA due, interview, ghosted 14 days (Slack and Mac)

Measure: email-to-alert latency.

### Phase 6: Importance model
Branch: `phase-6-importance`
- [ ] 6.1 Labels from behavior (replied, starred, opened fast, archived unread)
- [ ] 6.2 Features: sender, thread, category
- [ ] 6.3 Train logistic regression or gradient boosting, time-based split

Measure: precision on the next week's mail.

### Phase 7: Scam detector
Branch: `phase-7-scam`
- [ ] 7.1 Labeled set of real and scam job emails
- [ ] 7.2 Signals: domain mismatch, payment language, urgency, model judgment
- [ ] 7.3 Train and evaluate

Measure: precision and recall.

### Phase 8: Menu bar app
Branch: `phase-8-menubar`
- [ ] 8.1 Localhost API on the daemon
- [ ] 8.2 SwiftUI `MenuBarExtra` with bird states (sleeping, reading, waving, alarmed, calendar)
- [ ] 8.3 Panel: important today, job pipeline, deadlines, scam warnings
- [ ] 8.4 Notifications

Measure: daemon idle CPU and RAM over a full day.

### Stretch
- Morning digest to Slack
- Reply drafts in my voice (drafts only, never auto-send)
- Speculative decoding (0.8B drafts, 2B verifies)

## PR template

```
## What we built
- One short sentence per item.

## Numbers
- Metric: value (how measured)

## Next
- First task of the next phase.
```
