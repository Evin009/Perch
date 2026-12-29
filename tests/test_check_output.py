"""Tests with a tiny random model and a fake llama.cpp, so no real model is needed."""

import copy
import json
import weakref
from types import SimpleNamespace

import pytest
import torch

from perch.engine import check_output
from perch.engine.check_output import PROMPTS, first_difference, score_gap, summary
from perch.engine.generate import greedy_cached
from tests.test_generate import tiny_model  # noqa: F401  (a fixture)

WRONG_PROMPT, WRONG_AT = 2, 3  # the fake llama.cpp changes this token of this answer


@pytest.mark.parametrize("a, b, want", [
    ([1, 2, 3], [1, 2, 3], None),
    ([], [], None),
    ([9, 2, 3], [1, 2, 3], 0),
    ([1, 2, 3], [1, 2, 4], 2),
    ([1, 5, 3], [1, 6, 4], 1),  # the first one, not the last
    ([1, 2], [1, 2, 3], 2),     # one goes on where the other one ends
    ([1, 2, 3], [1, 2], 2),
    ([], [1], 0),
])
def test_first_difference(a, b, want):
    assert first_difference(a, b) == want


class ScoreModel:
    """Scores after any text: token 7 gets 5.0, token 8 gets 4.875, token 9 gets 1.0."""
    device = "cpu"

    def __init__(self):
        self.seen = []

    def __call__(self, input_ids, use_cache, logits_to_keep):
        self.seen.append(input_ids.tolist())
        logits = torch.zeros(1, 1, 20)
        logits[0, -1, [7, 8, 9]] = torch.tensor([5.0, 4.875, 1.0])
        return SimpleNamespace(logits=logits)


def test_score_gap_is_a_minus_b_after_the_shared_text():
    model = ScoreModel()
    assert score_gap(model, [1, 2], [3, 8, 4], [3, 7, 5]) == (-0.125, True)
    assert score_gap(model, [1, 2], [7], [9]) == (4.0, False)
    assert model.seen == [[[1, 2, 3]], [[1, 2]]]


def test_no_score_gap_without_two_tokens_to_compare():
    model = ScoreModel()
    assert score_gap(model, [1], [3, 4], [3, 4]) == (None, None)
    assert score_gap(model, [1], [3], [3, 4]) == (None, None)
    assert model.seen == []


def test_prompts_are_the_ones_of_the_first_check():
    assert {check: len(texts) for check, texts in PROMPTS.items()} == {
        "cached": 9, "no_cache": 3, "llama": 18, "float32": 18}
    assert all(len(set(texts)) == len(texts) for texts in PROMPTS.values())


class FakeTokenizer:
    eos_token_id = 0

    def apply_chat_template(self, messages, **_):
        text = messages[0]["content"]
        return {"input_ids": [ord(c) % 63 + 1 for c in text[:4] + text[-4:]] + [len(text) % 63 + 1]}

    def decode(self, tokens):
        return " ".join(map(str, tokens))


@pytest.fixture
def run(tiny_model, monkeypatch, tmp_path):  # noqa: F811
    """Runs the script. Returns its rows and the engines it started, in order."""
    started, alive = [], []

    def nothing_in_memory():
        return all(ref() is None for ref in alive)

    def load_model(model, dtype, device):
        assert nothing_in_memory()
        started.append(("torch", model, dtype, device))
        loaded = copy.deepcopy(tiny_model)
        alive.append(weakref.ref(loaded))
        return loaded

    class FakeLlama:
        def __init__(self, path, device):
            assert nothing_in_memory()
            alive.append(weakref.ref(self))
            started.append(("llama", path.name, device))
            self.calls = 0

        def greedy(self, prompt, max_new_tokens, stop_ids):
            self.calls += 1
            answer = greedy_cached(tiny_model, torch.tensor([prompt]), max_new_tokens, stop_ids)
            if self.calls == WRONG_PROMPT:
                answer[WRONG_AT] = answer[WRONG_AT] % 63 + 1
            return answer

        def version(self):
            return "1.2.3"

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

    def empty_cache():
        assert nothing_in_memory()  # else the GPU memory of the model is not given back

    monkeypatch.setattr(torch.backends.mps, "is_available", lambda: True)
    monkeypatch.setattr(torch.mps, "empty_cache", empty_cache)
    monkeypatch.setattr(check_output, "load_model", load_model)
    monkeypatch.setattr(check_output, "LlamaServer", FakeLlama)
    monkeypatch.setattr(check_output, "NEW_TOKENS", 6)
    monkeypatch.setattr(check_output, "GGUF_DIR", tmp_path)
    monkeypatch.setattr(check_output.AutoTokenizer, "from_pretrained", lambda *_, **__: FakeTokenizer())
    for model in ("0.8B", "2B"):
        for kind in ("bf16", "f16"):
            (tmp_path / f"Qwen3.5-{model}-{kind}.gguf").touch()

    def call(*args):
        out = tmp_path / "rows.jsonl"
        monkeypatch.setattr("sys.argv", ["check_output", "--out", str(out), *args])
        check_output.main()
        return [json.loads(line) for line in out.read_text().splitlines()], started
    return call


def pair(row):
    return tuple(row[f"{key}_{side}"] for side in "ab" for key in ("engine", "dtype", "device"))


def different(rows):
    return [(r["prompt"], r["first_difference"]) for r in rows if not r["same"]]


@pytest.mark.parametrize("check, model, count", [("cached", "0.8B", 9), ("cached", "2B", 9), ("no_cache", "0.8B", 3)])
def test_ours_against_generate(run, check, model, count):
    rows, started = run("--check", check, "--model", model)
    assert started == [("torch", model, "bfloat16", "mps")]
    assert [r["prompt"] for r in rows] == list(range(1, count + 1))
    assert {pair(r) for r in rows} == {(check, "bfloat16", "mps", "hf", "bfloat16", "mps")}
    assert different(rows) == []


@pytest.mark.parametrize("check", ["cached", "no_cache"])
def test_a_wrong_loop_does_not_pass(run, monkeypatch, check):
    right = check_output.OURS[check]

    def wrong(*args, **kwargs):
        answer = right(*args, **kwargs)
        return answer[:-1] + [answer[-1] % 63 + 1]

    monkeypatch.setitem(check_output.OURS, check, wrong)
    rows, _ = run("--check", check)
    assert different(rows) == [(r["prompt"], r["new_tokens_a"] - 1) for r in rows]


def test_ours_against_llama(run):
    rows, started = run("--check", "llama", "--model", "2B")
    assert started == [("torch", "2B", "bfloat16", "mps"),
                       ("llama", "Qwen3.5-2B-bf16.gguf", "mps"), ("llama", "Qwen3.5-2B-f16.gguf", "cpu")]
    gpu, cpu = rows[:18], rows[18:]
    assert {pair(r) for r in gpu} == {("cached", "bfloat16", "mps", "llama", "bfloat16", "mps")}
    assert {pair(r) for r in cpu} == {("cached", "bfloat16", "mps", "llama", "float16", "cpu")}
    for part in (gpu, cpu):
        assert [r["prompt"] for r in part] == list(range(1, 19))
        assert different(part) == [(WRONG_PROMPT, WRONG_AT)]


def test_float32_reference(run, tiny_model):  # noqa: F811
    rows, started = run("--check", "float32")
    assert started == [("torch", "0.8B", "bfloat16", "mps"), ("llama", "Qwen3.5-0.8B-bf16.gguf", "mps"),
                       ("torch", "0.8B", "float32", "cpu")]
    ours, llama, both = rows[:18], rows[18:36], rows[36:]
    assert {pair(r) for r in ours} == {("cached", "bfloat16", "mps", "cached", "float32", "cpu")}
    assert {pair(r) for r in llama} == {("llama", "bfloat16", "mps", "cached", "float32", "cpu")}
    assert {pair(r) for r in both} == {("cached", "bfloat16", "mps", "llama", "bfloat16", "mps")}
    assert different(ours) == []
    assert different(llama) == different(both) == [(WRONG_PROMPT, WRONG_AT)]
    assert all((r["float32_gap"] is None) == r["same"] for r in rows)
    # Ours is the model's own best token here, so it scores higher than the changed one.
    assert both[WRONG_PROMPT - 1]["float32_gap"] == -llama[WRONG_PROMPT - 1]["float32_gap"] > 0


def test_row_format(run):
    rows, _ = run("--check", "llama")
    row = rows[WRONG_PROMPT - 1]
    a, b = row.pop("text_a").split(), row.pop("text_b").split()
    assert a[:WRONG_AT] == b[:WRONG_AT] and a[WRONG_AT] != b[WRONG_AT]
    assert row == {
        "check": "llama", "model": "0.8B", "max_new_tokens": 6, "machine": check_output.platform.machine(),
        "torch": torch.__version__, "transformers": check_output.transformers.__version__,
        "engine_a": "cached", "dtype_a": "bfloat16", "device_a": "mps",
        "engine_b": "llama", "dtype_b": "bfloat16", "device_b": "mps",
        "prompt": WRONG_PROMPT, "prompt_tokens": 9, "new_tokens_a": len(a), "new_tokens_b": len(b),
        "same": False, "first_difference": WRONG_AT, "llama_cpp": "1.2.3"}


def test_out_appends(run):
    run("--check", "no_cache")
    rows, _ = run("--check", "cached")
    assert [r["check"] for r in rows] == ["no_cache"] * 3 + ["cached"] * 9


def test_summary_counts_the_same_answers(run):
    rows, _ = run("--check", "float32")
    first, *rest = summary(rows[36:]).splitlines()
    assert "same answer on 17 of 18" in first
    assert len(rest) == 1 and f"prompt {WRONG_PROMPT} " in rest[0] and f"differs at {WRONG_AT}, float32 gap" in rest[0]


@pytest.mark.parametrize("check", ["no_cache", "float32"])
def test_small_model_checks_refuse_2b(run, check, capsys):
    with pytest.raises(SystemExit):
        run("--check", check, "--model", "2B")
    assert "0.8B only" in capsys.readouterr().err


def test_missing_gguf_stops_before_any_model_loads(run, tmp_path, capsys):
    (tmp_path / "Qwen3.5-0.8B-f16.gguf").unlink()
    with pytest.raises(SystemExit):
        run("--check", "llama")
    assert "Qwen3.5-0.8B-f16.gguf" in capsys.readouterr().err
