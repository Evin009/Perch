# Benchmarks

Raw results, one JSON line per measurement.

## 2.1_generate.jsonl
Baseline: Hugging Face `generate()`, measured 2026-12-18 with `perch/engine/bench_generate.py`.

- Machine: M3 MacBook, 16 GB RAM, on power.
- Each row is the median of 3 runs after 1 warmup, 64 new tokens, greedy.
- The machine was not idle: an iCloud sync process used about one CPU core the whole time. Rerun on an idle machine before quoting these numbers.
- CPU uses float32. With bfloat16 the CPU managed only 0.9 tok/s in a short check (256 tokens, 2 runs), against 16.1 tok/s with float32.
- The 2B model was not run on the CPU. float32 would need most of the RAM. Left for task 2.4.
- `load_s` is with the files already cached by macOS. A first load after a restart will be slower.

## 2.2_no_cache.jsonl
Our own greedy loop with no cache, measured 2026-12-18 the same way (0.8B, MPS, bfloat16), with the same iCloud sync running.

- It rereads the whole text for every new token, so it gets slower as the email gets longer.
- 4096 tokens was not run, to save time.
- Output check: on 3 prompts with the real 0.8B model, it gave the same tokens as `generate()` when both stop at `<|im_end|>`.

## 2.3_cached.jsonl
Our own loop with our own cache (`perch/engine/cache.py`), measured 2026-12-18 the same way (MPS, bfloat16), with the same iCloud sync running.

- Output check: same tokens as `generate()` on 18 of 18 prompts (0.8B and 2B, 104 to 2,514 prompt tokens, up to 80 new tokens).
