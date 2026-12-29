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

## 2.4_compare.jsonl
Our cached engine against llama.cpp 1.2.0 (Homebrew), on CPU and GPU (MPS / Metal), measured 2026-12-18 with `perch/engine/bench_generate.py`.

- Machine: M3 MacBook, 16 GB RAM, on power. Everyday apps were open. Each engine started only after three checks in a row showed the CPU at least 88% idle.
- Each row is the median of 3 runs after 1 warmup, 64 new tokens, greedy. All engines get the same token ids.
- llama.cpp runs as `llama-server` on localhost, so its times include the local HTTP call.
- `footprint_gb` is what macOS charges the engine's process for, GPU memory included. llama.cpp loads with `--load-mode none`, so its weights are counted.
- The llama.cpp memory rows were measured with the server's default prompt cache on. Perch now turns it off (#85), which makes 0.8B slightly smaller. See `2.4_cache_ram.jsonl` below. 2B was not measured again.
- Number types: bf16 on the GPU. On the CPU, the faster type for each engine: float32 for ours, f16 for llama.cpp (bf16 gave it about 7 tok/s against about 18 in a short check, 0.8B, 256 tokens).
- Not measured: our engine with 2B on the CPU. The machine did not go quiet again before the 90 minute limit.
- Output check, 18 made-up chat prompts (56 to 1,027 tokens, up to 80 new tokens), llama.cpp against our engine on the GPU: the same answer on 14 of 18 (0.8B) and 15 of 18 (2B).
- For 0.8B, the same 18 prompts against our engine in float32: llama.cpp bf16 matched 18 of 18, ours in bf16 matched 14 of 18. At each difference the float32 scores of the two tokens were within 0.13. Not checked for 2B.

The GGUF files come from the same Hugging Face weights, made with the converter in the llama.cpp v1.2.0 source:

    python convert_hf_to_gguf.py <Qwen snapshot folder> --outtype bf16 \
        --outfile "$HOME/Library/Application Support/Perch/models/Qwen3.5-0.8B-bf16.gguf"

Same for `2B`, and with `--outtype f16` for the CPU files.

## 2.4_cache_ram.jsonl
llama-server memory with its prompt cache on (`cache_ram_mib` 8192, the default) and off (0), 0.8B, measured 2026-12-29 with a one-off script that uses the functions of `perch/engine/bench_generate.py`.

- `bench_pattern`: the same requests as `2.4_compare.jsonl`. With the cache on, the memory is the same as in those rows. With it off, it is 0.03 to 0.04 GB lower.
- `24_different_prompts`: 24 random prompts of 1,000 tokens, 8 new tokens each, memory after each one. With the cache on it grew from 2.22 to 3.79 GB. With it off it stayed at 2.22 GB.
- Memory only. The laptop was busy and on battery, so the speeds of this check are not kept.
