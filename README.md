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

Phase 2: Local engine. Built and measured, in review. The model does not read synced mail yet, that is Phase 3. See [BUILD_PLAN.md](BUILD_PLAN.md) for all phases.

## Results

Filled in only with measured numbers as each phase ships.

| Metric | Value | How measured |
|---|---|---|
| Backfill time | Not measured yet | Needs one uninterrupted run from an empty database |
| Emails synced | 42,356 | `perch status` on 2026-12-18, mail since 2024-01-01, no spam or trash listed |
| Missed emails | 0 of 42,355 | `perch verify` on 2026-12-18: Gmail message ids compared with the database |
| Engine tok/s (CPU / MPS / llama.cpp) | See [Engine speed](#engine-speed) | `perch/engine/bench_generate.py` on 2026-12-18 |
| Classifier accuracy (0.8B / 2B) | | |
| Emails/sec (naive / batched / quantized) | | |
| Email-to-alert latency | | |
| Importance precision | | |
| Scam precision / recall | | |
| Daemon idle CPU / RAM | | |

### Engine speed

Our own PyTorch engine against llama.cpp 1.2.0, with a 1,024 token prompt.

| Model | Engine | Runs on | Tokens per second | Time to first token | Memory |
|---|---|---|---|---|---|
| 0.8B | Ours | GPU (MPS) | 44.3 | 0.59 s | 2.78 GB |
| 0.8B | llama.cpp | GPU (Metal) | 50.2 | 0.52 s | 2.26 GB |
| 0.8B | Ours | CPU | 14.9 | 1.42 s | 3.59 GB |
| 0.8B | llama.cpp | CPU | 18.5 | 3.04 s | 1.82 GB |
| 2B | Ours | GPU (MPS) | 21.6 | 1.22 s | 4.56 GB |
| 2B | llama.cpp | GPU (Metal) | 23.9 | 1.13 s | 4.84 GB |
| 2B | Ours | CPU | Not measured | Not measured | Not measured |
| 2B | llama.cpp | CPU | 6.9 | 5.50 s | 3.96 GB |

Measured on 2026-12-18 on an M3 MacBook with 16 GB RAM, on power, with everyday apps open. Each row is the median of 3 runs after 1 warmup, 64 new tokens, greedy. Tokens per second does not include the time to first token. Memory is what macOS charges the engine's process for, GPU memory included. Weights are bf16 on the GPU. On the CPU they are float32 for ours and f16 for llama.cpp, the faster type for each. The llama.cpp memory was measured with its prompt cache on, which is the server's default. Perch now turns it off, which made 0.8B 0.04 GB smaller in a check on 2026-12-29. 2B was not measured again.

Other prompt lengths and the output checks are in [benchmarks/README.md](benchmarks/README.md).

## Docs

- [plan.md](plan.md): full design
- [BUILD_PLAN.md](BUILD_PLAN.md): phases, branches, tasks
- [CLAUDE.md](CLAUDE.md): how Claude works on this repo
- [AGENTS.md](AGENTS.md): the agent team and the PR flow
