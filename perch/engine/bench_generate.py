"""Task 2.1: baseline speed and memory of Hugging Face generate().

    python -m perch.engine.bench_generate --model 0.8B --device cpu --out results.jsonl

One model and one device per process, so memory numbers do not mix.
Prompts are made-up text cut to an exact token count: speed depends on the
length, not the words, and no real mail ends up in the repo or the results.

For each prompt length: one untimed warmup, then --runs timed runs (median).
    ttft_s      start of generate() to first token (reading the prompt)
    decode_tps  tokens per second after the first token
"""

import argparse
import json
import platform
import resource
import statistics
import time

import psutil
import torch
import transformers
from transformers import AutoTokenizer, Qwen3_5ForCausalLM

MODELS = {"0.8B": "Qwen/Qwen3.5-0.8B", "2B": "Qwen/Qwen3.5-2B"}
GB = 1024 ** 3

SAMPLE_EMAIL = """Hi Sam,

Thank you for applying for the Software Engineer role at Example Corp. We liked
your background and would like to invite you to a 45 minute video interview next
week. Please pick a time that works for you before Friday. You will talk with two
engineers about a past project and work through a short coding exercise.

Best regards,
The Example Corp Recruiting Team

"""


class TokenClock:
    """generate() streamer that records when each token arrives.

    generate() hands over the prompt first, then each new token already copied
    to the CPU. The copy waits for the GPU, so the times are real on MPS too.
    """

    def __init__(self):
        self.times: list[float] = []
        self._seen_prompt = False

    def put(self, value):
        if self._seen_prompt:
            self.times.append(time.perf_counter())
        self._seen_prompt = True

    def end(self):
        pass


def make_prompt(tokenizer, n_tokens: int) -> torch.Tensor:
    ids = tokenizer(SAMPLE_EMAIL, add_special_tokens=False)["input_ids"]
    repeated = ids * (n_tokens // len(ids) + 1)
    return torch.tensor([repeated[:n_tokens]])


def timed_generate(model, input_ids, new_tokens: int) -> tuple[float, float]:
    """Returns (time to first token, decode tokens per second)."""
    clock = TokenClock()
    start = time.perf_counter()
    model.generate(
        input_ids,
        attention_mask=torch.ones_like(input_ids),
        do_sample=False,
        min_new_tokens=new_tokens,  # never stop early, so every run does equal work
        max_new_tokens=new_tokens,
        streamer=clock,
    )
    assert len(clock.times) == new_tokens, f"expected {new_tokens}, got {len(clock.times)}"
    return clock.times[0] - start, (new_tokens - 1) / (clock.times[-1] - clock.times[0])


def memory(device: str) -> dict:
    out = {"rss_gb": psutil.Process().memory_info().rss / GB,
           "peak_rss_gb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / GB}  # bytes on macOS
    if device == "mps":
        out["mps_gb"] = torch.mps.driver_allocated_memory() / GB
    return {k: round(v, 2) for k, v in out.items()}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", choices=MODELS, default="0.8B")
    ap.add_argument("--device", choices=["cpu", "mps"], default="cpu")
    ap.add_argument("--dtype", choices=["bfloat16", "float16", "float32"], default="bfloat16")
    ap.add_argument("--lengths", type=int, nargs="+", default=[256, 1024, 4096])
    ap.add_argument("--new-tokens", type=int, default=64)
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--out", help="append one JSON line per prompt length")
    args = ap.parse_args()

    name = MODELS[args.model]
    tokenizer = AutoTokenizer.from_pretrained(name, local_files_only=True)
    t0 = time.perf_counter()
    model, info = Qwen3_5ForCausalLM.from_pretrained(
        name, dtype=getattr(torch, args.dtype), local_files_only=True, output_loading_info=True)
    # A silently random layer would still give a speed, just for a broken model.
    assert not info["missing_keys"], f"weights missing: {sorted(info['missing_keys'])[:5]}"
    model = model.to(args.device).eval()
    load_s = time.perf_counter() - t0
    base = {"model": args.model, "device": args.device, "dtype": args.dtype,
            "load_s": round(load_s, 1), "torch": torch.__version__,
            "transformers": transformers.__version__, "machine": platform.machine()}
    print(f"{args.model} {args.device} {args.dtype}: loaded in {load_s:.1f}s, {memory(args.device)}",
          flush=True)

    # Sanity check: the model must actually answer before its speed means anything.
    chat = tokenizer.apply_chat_template(
        [{"role": "user", "content": SAMPLE_EMAIL + "Is this email about a job? Answer yes or no."}],
        add_generation_prompt=True, enable_thinking=False, return_tensors="pt", return_dict=True,
    ).to(args.device)
    reply = model.generate(**chat, do_sample=False, max_new_tokens=8)
    answer = tokenizer.decode(reply[0, chat["input_ids"].shape[1]:], skip_special_tokens=True)
    print(f"sanity answer: {answer.strip()!r}", flush=True)

    for n in args.lengths:
        ids = make_prompt(tokenizer, n).to(args.device)
        timed_generate(model, ids, args.new_tokens)  # warmup, not recorded
        runs = [timed_generate(model, ids, args.new_tokens) for _ in range(args.runs)]
        row = {**base, "prompt_tokens": n, "new_tokens": args.new_tokens, "runs": args.runs,
               "ttft_s": round(statistics.median(r[0] for r in runs), 3),
               "decode_tps": round(statistics.median(r[1] for r in runs), 1),
               **memory(args.device)}
        print(f"  {n:>5} tokens: ttft {row['ttft_s']}s, decode {row['decode_tps']} tok/s, "
              f"{memory(args.device)}", flush=True)
        if args.out:
            with open(args.out, "a") as f:
                f.write(json.dumps(row) + "\n")


if __name__ == "__main__":
    main()
