"""Speed and memory of text generation: Hugging Face generate(), our own loop, or llama.cpp.

    python -m perch.engine.bench_generate --model 0.8B --device mps --engine hf --out results.jsonl

One model and one device per process, so memory numbers do not mix.
Prompts are made-up text cut to an exact token count: speed depends on the
length, not the words, and no real mail ends up in the repo or the results.

For each prompt length: one untimed warmup, then --runs timed runs (median).
    ttft_s      start of generate() to first token (reading the prompt)
    decode_tps  tokens per second after the first token
    footprint_gb, peak_footprint_gb
                what macOS charges the engine's process for, GPU memory included

llama.cpp needs a GGUF file made from the same weights (see benchmarks/README.md).
"""

import argparse
import atexit
import ctypes
import json
import os
import platform
import resource
import statistics
import time

import psutil
import torch
import transformers
from transformers import AutoTokenizer, Qwen3_5ForCausalLM

from perch.config import PERCH_HOME
from perch.engine.generate import greedy_cached, greedy_no_cache
from perch.engine.llama_server import LlamaServer

MODELS = {"0.8B": "Qwen/Qwen3.5-0.8B", "2B": "Qwen/Qwen3.5-2B"}
OURS = {"cached": greedy_cached, "no_cache": greedy_no_cache}
GGUF_DIR = PERCH_HOME / "models"
GGUF_TYPES = {"bfloat16": "bf16", "float16": "f16"}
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


def timed_generate(model, input_ids, new_tokens: int, engine: str) -> tuple[float, float]:
    """Returns (time to first token, decode tokens per second).

    No engine may stop early, so every run does equal work.
    """
    start = time.perf_counter()
    if engine == "hf":
        clock = TokenClock()
        model.generate(
            input_ids,
            attention_mask=torch.ones_like(input_ids),
            do_sample=False,
            min_new_tokens=new_tokens,
            max_new_tokens=new_tokens,
            streamer=clock,
        )
        times = clock.times
    elif engine == "llama":
        times = []
        model.greedy(input_ids[0].tolist(), new_tokens, ignore_eos=True,
                     on_token=lambda _: times.append(time.perf_counter()))
        assert model.streamed, "llama.cpp did not stream every token, so the times are wrong"
    else:
        times = []
        OURS[engine](model, input_ids, new_tokens,
                     on_token=lambda _: times.append(time.perf_counter()))
    assert len(times) == new_tokens, f"expected {new_tokens}, got {len(times)}"
    return times[0] - start, (new_tokens - 1) / (times[-1] - times[0])


def footprint(pid: int) -> tuple[int, int]:
    """(now, peak) physical footprint in bytes, the number Activity Monitor shows.

    RSS misses GPU memory, so it cannot compare a CPU engine with a GPU one.
    """
    # struct rusage_info_v4 in <sys/resource.h>: a 16 byte uuid, then 64 bit counters.
    info = (ctypes.c_uint64 * 64)()
    if ctypes.CDLL(None, use_errno=True).proc_pid_rusage(pid, 4, ctypes.byref(info)) != 0:
        raise OSError(ctypes.get_errno(), f"proc_pid_rusage failed for {pid}")
    return info[9], info[30]  # ri_phys_footprint, ri_lifetime_max_phys_footprint


def memory(device: str, server_pid: int | None = None) -> dict:
    now, peak = footprint(server_pid or os.getpid())
    out = {"footprint_gb": now / GB, "peak_footprint_gb": peak / GB}
    if server_pid:
        return {k: round(v, 2) for k, v in out.items()}
    out["rss_gb"] = psutil.Process().memory_info().rss / GB
    out["peak_rss_gb"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / GB  # bytes on macOS
    if device == "mps":
        out["mps_gb"] = torch.mps.driver_allocated_memory() / GB
    return {k: round(v, 2) for k, v in out.items()}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", choices=MODELS, default="0.8B")
    ap.add_argument("--device", choices=["cpu", "mps"], default="cpu")
    ap.add_argument("--dtype", choices=["bfloat16", "float16", "float32"], default="bfloat16")
    ap.add_argument("--engine", choices=["hf", *OURS, "llama"], default="hf")
    ap.add_argument("--lengths", type=int, nargs="+", default=[256, 1024, 4096])
    ap.add_argument("--new-tokens", type=int, default=64)
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--out", help="append one JSON line per prompt length")
    args = ap.parse_args()

    name = MODELS[args.model]
    tokenizer = AutoTokenizer.from_pretrained(name, local_files_only=True)
    t0 = time.perf_counter()
    if args.engine == "llama":
        if args.dtype not in GGUF_TYPES:
            ap.error("llama runs bfloat16 or float16")
        model = LlamaServer(GGUF_DIR / f"Qwen3.5-{args.model}-{GGUF_TYPES[args.dtype]}.gguf", args.device)
        atexit.register(model.close)
        server_pid = model.process.pid
    else:
        model, info = Qwen3_5ForCausalLM.from_pretrained(
            name, dtype=getattr(torch, args.dtype), local_files_only=True, output_loading_info=True)
        # A silently random layer would still give a speed, just for a broken model.
        assert not info["missing_keys"], f"weights missing: {sorted(info['missing_keys'])[:5]}"
        model = model.to(args.device).eval()
        server_pid = None
    load_s = time.perf_counter() - t0
    base = {"engine": args.engine, "model": args.model, "device": args.device, "dtype": args.dtype,
            "load_s": round(load_s, 1), "machine": platform.machine()}
    if args.engine == "llama":
        base["llama_cpp"] = model.version()
    else:
        base |= {"torch": torch.__version__, "transformers": transformers.__version__}
    print(f"{args.model} {args.device} {args.dtype}: loaded in {load_s:.1f}s, {memory(args.device, server_pid)}",
          flush=True)

    # Sanity check: the model must actually answer before its speed means anything.
    chat = tokenizer.apply_chat_template(
        [{"role": "user", "content": SAMPLE_EMAIL + "Is this email about a job? Answer yes or no."}],
        add_generation_prompt=True, enable_thinking=False, return_tensors="pt", return_dict=True,
    ).to(args.device)
    if args.engine == "llama":
        reply = model.greedy(chat["input_ids"][0].tolist(), 8)
    elif args.engine == "hf":
        reply = model.generate(**chat, do_sample=False, max_new_tokens=8)
        reply = reply[0, chat["input_ids"].shape[1]:]
    else:
        reply = OURS[args.engine](model, chat["input_ids"], 8, stop_ids={tokenizer.eos_token_id})
    answer = tokenizer.decode(reply, skip_special_tokens=True)
    print(f"sanity answer: {answer.strip()!r}", flush=True)

    for n in args.lengths:
        ids = make_prompt(tokenizer, n).to(args.device)
        timed_generate(model, ids, args.new_tokens, args.engine)  # warmup, not recorded
        runs = [timed_generate(model, ids, args.new_tokens, args.engine) for _ in range(args.runs)]
        row = {**base, "prompt_tokens": n, "new_tokens": args.new_tokens, "runs": args.runs,
               "ttft_s": round(statistics.median(r[0] for r in runs), 3),
               "decode_tps": round(statistics.median(r[1] for r in runs), 1),
               **memory(args.device, server_pid)}
        print(f"  {n:>5} tokens: ttft {row['ttft_s']}s, decode {row['decode_tps']} tok/s, "
              f"{memory(args.device, server_pid)}", flush=True)
        if args.out:
            with open(args.out, "a") as f:
                f.write(json.dumps(row) + "\n")


if __name__ == "__main__":
    main()
