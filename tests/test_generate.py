from types import SimpleNamespace

import pytest
import torch

from perch.engine.generate import greedy_no_cache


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


def test_matches_hugging_face_on_a_tiny_random_model():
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
    model = Qwen3_5ForCausalLM(config).to(torch.float32).eval()
    prompt = torch.randint(1, 64, (1, 12))
    theirs = model.generate(prompt, attention_mask=torch.ones_like(prompt),
                            do_sample=False, max_new_tokens=10)[0, 12:].tolist()
    assert greedy_no_cache(model, prompt, 10) == theirs
