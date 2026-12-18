from types import SimpleNamespace

import pytest
import torch

from perch.engine.cache import HybridCache
from perch.engine.generate import greedy_cached, greedy_no_cache


class CountingModel:
    """Most likely next token is always the last token + 1."""

    def __init__(self):
        self.lengths = []

    def __call__(self, input_ids, use_cache, logits_to_keep):
        assert use_cache is False
        self.lengths.append(input_ids.shape[1])
        logits = torch.zeros(1, logits_to_keep, 50)
        logits[0, -1, int(input_ids[0, -1]) + 1] = 1.0
        return SimpleNamespace(logits=logits)


def test_returns_only_new_tokens_and_rereads_everything():
    model = CountingModel()
    assert greedy_no_cache(model, torch.tensor([[3, 4, 5]]), max_new_tokens=4) == [6, 7, 8, 9]
    assert model.lengths == [3, 4, 5, 6]


def test_stops_after_stop_token():
    assert greedy_no_cache(CountingModel(), torch.tensor([[5]]), 10, stop_ids={8}) == [6, 7, 8]


def test_on_token_sees_each_token_in_order():
    seen = []
    out = greedy_no_cache(CountingModel(), torch.tensor([[1]]), 3, on_token=seen.append)
    assert seen == out == [2, 3, 4]


def test_rejects_batches_and_empty_prompts():
    for shape in ((2, 3), (1, 0)):
        with pytest.raises(ValueError):
            greedy_no_cache(CountingModel(), torch.zeros(shape, dtype=torch.long), 1)


@pytest.fixture(scope="module")
def tiny_model():
    """Random weights, but the real Qwen 3.5 code with both kinds of layers."""
    from transformers import Qwen3_5ForCausalLM, Qwen3_5TextConfig

    torch.manual_seed(0)
    config = Qwen3_5TextConfig(
        vocab_size=64, hidden_size=32, intermediate_size=64, num_hidden_layers=4,
        num_attention_heads=4, num_key_value_heads=2, head_dim=8,
        linear_key_head_dim=8, linear_value_head_dim=8,
        linear_num_key_heads=4, linear_num_value_heads=4,
        layer_types=["linear_attention"] * 3 + ["full_attention"],
        pad_token_id=0, eos_token_id=None, bos_token_id=None,
    )
    return Qwen3_5ForCausalLM(config).to(torch.float32).eval()


def prompt_of(length):
    return torch.randint(1, 64, (1, length), generator=torch.Generator().manual_seed(length))


# 1 and 2 are shorter than the convolution window; 64 and 65 sit on either side of
# the chunk size the linear attention layers work in.
@pytest.mark.parametrize("length", [1, 2, 3, 12, 64, 65, 200])
@pytest.mark.parametrize("ours", [greedy_no_cache, greedy_cached])
def test_matches_hugging_face(tiny_model, ours, length):
    prompt = prompt_of(length)
    theirs = tiny_model.generate(prompt, attention_mask=torch.ones_like(prompt),
                                 do_sample=False, max_new_tokens=20)[0, length:].tolist()
    assert ours(tiny_model, prompt, 20) == theirs


def test_cached_scores_match_rereading_everything(tiny_model):
    """Compares the raw scores: a wrong cache can still pick the right word by luck."""
    tokens = prompt_of(40)
    cache = HybridCache(tiny_model.config, max_length=40)
    masks = {"full_attention": None, "linear_attention": None}
    with torch.inference_mode():
        for start, end in [(0, 30)] + [(i, i + 1) for i in range(30, 40)]:
            got = tiny_model(input_ids=tokens[:, start:end], attention_mask=masks, cache=cache,
                             use_cache=True, logits_to_keep=1).logits
            cache.advance(end - start)
            want = tiny_model(input_ids=tokens[:, :end], use_cache=False, logits_to_keep=1).logits
            torch.testing.assert_close(got, want, atol=1e-4, rtol=1e-4)


def test_cached_reads_the_prompt_once_then_one_token_each(tiny_model):
    seen = []
    hook = tiny_model.model.embed_tokens.register_forward_hook(
        lambda mod, args, out: seen.append(args[0].shape[1]))
    try:
        greedy_cached(tiny_model, prompt_of(12), 4)
    finally:
        hook.remove()
    assert seen == [12, 1, 1, 1]


def test_cached_stops_after_stop_token_and_reports_tokens(tiny_model):
    full = greedy_cached(tiny_model, prompt_of(12), 10)
    stop = full[3]
    seen = []
    out = greedy_cached(tiny_model, prompt_of(12), 10, stop_ids={stop}, on_token=seen.append)
    assert out == seen == full[:full.index(stop) + 1]


def test_cache_refuses_to_overflow(tiny_model):
    cache = HybridCache(tiny_model.config, max_length=4)
    with pytest.raises(ValueError, match="cache is full"):
        tiny_model(input_ids=prompt_of(5), cache=cache, use_cache=True,
                   attention_mask={"full_attention": None, "linear_attention": None})
