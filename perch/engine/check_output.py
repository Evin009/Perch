"""Do our engine, Hugging Face generate() and llama.cpp give the same answers?

    python -m perch.engine.check_output --check cached --model 0.8B --out results.jsonl

One check and one model per process, so a long run can be split:
    cached      our cached loop against generate(), 9 prompts
    no_cache    our loop without a cache against generate(), the 3 short prompts of `cached`
                (0.8B only; the script of the first 2.2 check was lost, so its prompts may
                have been different)
    llama       our cached loop on the GPU against llama.cpp, bf16 on the GPU and f16 on
                the CPU, 18 prompts
    float32     bf16 of both engines against our loop in float32 on the CPU, the 18 prompts
                of `llama` (0.8B only)

Everything is greedy, so there is no seed. The prompts are made up: no real mail ends
up in the repo or the results. Only one model is in memory at a time.

--out gets one JSON line per prompt and pair of engines (a and b):
    prompt              number of the prompt in PROMPTS[check], from 1
    first_difference    index of the first new token that is not the same, null if none
    float32_gap         `float32` only: score of a's token minus score of b's token at the
                        first difference, both from the float32 model. null if the answers
                        are the same, or if one is only longer than the other
    float32_top2        `float32` only: are these two tokens its two best ones?

llama.cpp needs a GGUF file made from the same weights (see benchmarks/README.md).
"""

import argparse
import gc
import json
import platform
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass

import torch
import transformers
from transformers import AutoTokenizer, Qwen3_5ForCausalLM

from perch.engine.bench_generate import GGUF_DIR, GGUF_TYPES, MODELS, OURS, SAMPLE_EMAIL
from perch.engine.llama_server import LlamaServer

NEW_TOKENS = 80

SHORT_QUESTIONS = [
    "Is this email about a job? Answer yes or no.",
    "Summarize this email in two sentences.",
    "Reply with JSON containing company, role and deadline.",
]
EMAILS = [
    SAMPLE_EMAIL,
    "Hi Sam,\n\nThank you for your interest in the Data Analyst role at Northwind. After careful "
    "review we have decided to move forward with other candidates.\n\nNorthwind Talent\n\n",
    "Your receipt from Corner Coffee. Total $14.20, paid with card ending 1111 on March 3. "
    "Thank you for your visit.\n\n",
]
QUESTIONS = [
    "Is this email about a job? Answer yes or no, then say why in one sentence.",
    "Summarize this email in two sentences.",
    'Return JSON with keys "category", "company" and "next_action".',
]
# An email is repeated to make a longer prompt.
_HF_PROMPTS = [SAMPLE_EMAIL * n + q for n in (1, 10, 30) for q in SHORT_QUESTIONS]
_LLAMA_PROMPTS = [email * n + q for n in (1, 12) for email in EMAILS for q in QUESTIONS]
PROMPTS = {"cached": _HF_PROMPTS, "no_cache": _HF_PROMPTS[:3],
           "llama": _LLAMA_PROMPTS, "float32": _LLAMA_PROMPTS}

# (dtype, device) of each llama.cpp run
LLAMA_RUNS = {"llama": [("bfloat16", "mps"), ("float16", "cpu")], "float32": [("bfloat16", "mps")]}
ONLY_SMALL = ("no_cache", "float32")


@dataclass
class Run:
    """The answers of one engine, one list of new tokens per prompt."""
    engine: str
    dtype: str
    device: str
    answers: list[list[int]]
    llama_cpp: str | None = None


def first_difference(a: Sequence[int], b: Sequence[int]) -> int | None:
    """Index of the first token that is not the same. None if the answers are equal."""
    if a == b:
        return None
    for i, (x, y) in enumerate(zip(a, b)):
        if x != y:
            return i
    return min(len(a), len(b))  # one answer goes on where the other one ends


@torch.inference_mode()
def score_gap(model, prompt: list[int], a: list[int], b: list[int]) -> tuple[float | None, bool | None]:
    """How the model scores the two tokens at the first difference: (a's minus b's, are they its top 2)."""
    i = first_difference(a, b)
    if i is None or i == min(len(a), len(b)):
        return None, None  # no two tokens to compare
    ids = torch.tensor([prompt + a[:i]], device=model.device)
    scores = model(input_ids=ids, use_cache=False, logits_to_keep=1).logits[0, -1]
    gap = float(scores[a[i]] - scores[b[i]])
    return round(gap, 3), {a[i], b[i]} == set(scores.topk(2).indices.tolist())


def compare(base: dict, tokenizer, prompts: list[list[int]], a: Run, b: Run, reference=None) -> list[dict]:
    """One row per prompt. reference is the float32 model, for the score gap."""
    rows = []
    for n, (prompt, x, y) in enumerate(zip(prompts, a.answers, b.answers, strict=True), start=1):
        diff = first_difference(x, y)
        row = {**base,
               "engine_a": a.engine, "dtype_a": a.dtype, "device_a": a.device,
               "engine_b": b.engine, "dtype_b": b.dtype, "device_b": b.device,
               "prompt": n, "prompt_tokens": len(prompt),
               "new_tokens_a": len(x), "new_tokens_b": len(y),
               "same": diff is None, "first_difference": diff}
        if reference is not None:
            row["float32_gap"], row["float32_top2"] = score_gap(reference, prompt, x, y)
        if version := a.llama_cpp or b.llama_cpp:
            row["llama_cpp"] = version
        rows.append({**row, "text_a": tokenizer.decode(x), "text_b": tokenizer.decode(y)})
    return rows


def load_model(model: str, dtype: str, device: str):
    loaded, info = Qwen3_5ForCausalLM.from_pretrained(
        MODELS[model], dtype=getattr(torch, dtype), local_files_only=True, output_loading_info=True)
    # A silently random layer would still give answers, just from a broken model.
    assert not info["missing_keys"], f"weights missing: {sorted(info['missing_keys'])[:5]}"
    return loaded.to(device).eval()


def with_model(model: str, dtype: str, device: str, work: Callable):
    """Load a model, return work(model), and free the memory before the next engine starts."""
    loaded = load_model(model, dtype, device)
    try:
        return work(loaded)
    finally:
        del loaded
        gc.collect()
        if torch.backends.mps.is_available():
            torch.mps.empty_cache()


def torch_run(engine: str, dtype: str, device: str, model, prompts: list[list[int]], stop: int) -> Run:
    answers = []
    for prompt in prompts:
        ids = torch.tensor([prompt], device=model.device)
        if engine == "hf":
            out = model.generate(ids, attention_mask=torch.ones_like(ids), do_sample=False,
                                 max_new_tokens=NEW_TOKENS, eos_token_id=stop)
            answers.append(out[0, len(prompt):].tolist())
        else:
            answers.append(OURS[engine](model, ids, NEW_TOKENS, stop_ids={stop}))
    return Run(engine, dtype, device, answers)


def gguf_path(model: str, dtype: str):
    return GGUF_DIR / f"Qwen3.5-{model}-{GGUF_TYPES[dtype]}.gguf"


def llama_run(model: str, dtype: str, device: str, prompts: list[list[int]], stop: int) -> Run:
    with LlamaServer(gguf_path(model, dtype), device) as llama:
        answers = [llama.greedy(p, NEW_TOKENS, stop_ids={stop}) for p in prompts]
        return Run("llama", dtype, device, answers, llama.version())


def run_check(check: str, model: str, tokenizer) -> Iterator[list[dict]]:
    """Yields the rows of each pair of engines as soon as the pair is done."""
    prompts = [tokenizer.apply_chat_template(
        [{"role": "user", "content": text}], add_generation_prompt=True, enable_thinking=False,
        return_dict=True)["input_ids"] for text in PROMPTS[check]]
    stop = tokenizer.eos_token_id
    base = {"check": check, "model": model, "max_new_tokens": NEW_TOKENS, "machine": platform.machine(),
            "torch": torch.__version__, "transformers": transformers.__version__}

    if check in ("cached", "no_cache"):
        ours, hf = with_model(model, "bfloat16", "mps", lambda m: [
            torch_run(engine, "bfloat16", "mps", m, prompts, stop) for engine in (check, "hf")])
        yield compare(base, tokenizer, prompts, ours, hf)
        return

    ours = with_model(model, "bfloat16", "mps",
                      lambda m: torch_run("cached", "bfloat16", "mps", m, prompts, stop))
    if check == "llama":
        for dtype, device in LLAMA_RUNS[check]:
            yield compare(base, tokenizer, prompts, ours, llama_run(model, dtype, device, prompts, stop))
        return

    [(dtype, device)] = LLAMA_RUNS[check]
    llama = llama_run(model, dtype, device, prompts, stop)

    def against_float32(m):
        ref = torch_run("cached", "float32", "cpu", m, prompts, stop)
        return [compare(base, tokenizer, prompts, a, b, reference=m)
                for a, b in ((ours, ref), (llama, ref), (ours, llama))]

    yield from with_model(model, "float32", "cpu", against_float32)


def summary(rows: list[dict]) -> str:
    first = rows[0]
    a, b = (" ".join(first[f"{key}_{side}"] for key in ("engine", "dtype", "device")) for side in "ab")
    lengths = [r["prompt_tokens"] for r in rows]
    lines = [f"{first['model']} {a} against {b}: same answer on {sum(r['same'] for r in rows)} of {len(rows)} "
             f"({min(lengths)} to {max(lengths)} prompt tokens)"]
    for r in rows:
        if not r["same"]:
            gap = f", float32 gap {r['float32_gap']}" if r.get("float32_gap") is not None else ""
            lines.append(f"  prompt {r['prompt']} ({r['prompt_tokens']} tokens): "
                         f"differs at {r['first_difference']}{gap}")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", choices=PROMPTS, required=True)
    ap.add_argument("--model", choices=MODELS, default="0.8B")
    ap.add_argument("--out", help="append one JSON line per prompt and pair of engines")
    args = ap.parse_args()
    if args.check in ONLY_SMALL and args.model != "0.8B":
        ap.error(f"{args.check} runs 0.8B only")
    # Before the slow part, not after it.
    missing = [str(path) for dtype, _ in LLAMA_RUNS.get(args.check, [])
               if not (path := gguf_path(args.model, dtype)).exists()]
    if missing:
        ap.error(f"GGUF files missing: {', '.join(missing)}")

    tokenizer = AutoTokenizer.from_pretrained(MODELS[args.model], local_files_only=True)
    for rows in run_check(args.check, args.model, tokenizer):
        print(summary(rows), flush=True)
        if args.out:
            with open(args.out, "a") as f:
                f.writelines(json.dumps(row) + "\n" for row in rows)


if __name__ == "__main__":
    main()
