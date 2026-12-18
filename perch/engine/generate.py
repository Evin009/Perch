"""Perch's own greedy generate loops.

Greedy: always take the most likely next token, so the same email always gives
the same answer.

greedy_cached is the one to use. It reads the prompt once, then feeds the model
only the newest token; HybridCache remembers the rest.

greedy_no_cache is the simple version. Every step reads the whole text again,
prompt included, to produce one token. It is slow on purpose: it is the "before"
number for the cache, and the reference answer in tests.
"""

from collections.abc import Callable, Collection

import torch

from perch.engine.cache import HybridCache

# One unpadded prompt needs no masks. Attention is still causal: without a mask,
# the model only looks back while reading the prompt, and a single new token has
# nothing after it. Batches with padding (Phase 4) will need real masks.
_NO_MASKS = {"full_attention": None, "linear_attention": None}


def _check_prompt(input_ids: torch.Tensor) -> None:
    if input_ids.ndim != 2 or input_ids.shape[0] != 1 or input_ids.shape[1] == 0:
        raise ValueError(f"expected one non-empty prompt, got shape {tuple(input_ids.shape)}")


@torch.inference_mode()
def greedy_cached(
    model,
    input_ids: torch.Tensor,
    max_new_tokens: int,
    stop_ids: Collection[int] = (),
    on_token: Callable[[int], None] | None = None,
) -> list[int]:
    """Same arguments and result as greedy_no_cache, but each step reads one token."""
    _check_prompt(input_ids)
    cache = HybridCache(model.config, max_length=input_ids.shape[1] + max_new_tokens)
    step = input_ids  # the whole prompt first, then one token at a time
    new: list[int] = []
    while len(new) < max_new_tokens:
        logits = model(input_ids=step, attention_mask=_NO_MASKS, cache=cache,
                       use_cache=True, logits_to_keep=1).logits
        cache.advance(step.shape[1])
        token = int(logits[0, -1].argmax())  # int() also waits for the GPU
        new.append(token)
        if on_token:
            on_token(token)
        if token in stop_ids:
            break
        step = input_ids.new_tensor([[token]])
    return new


@torch.inference_mode()
def greedy_no_cache(
    model,
    input_ids: torch.Tensor,
    max_new_tokens: int,
    stop_ids: Collection[int] = (),
    on_token: Callable[[int], None] | None = None,
) -> list[int]:
    """Continue one prompt (shape 1 x length). Returns only the new token ids.

    Stops after max_new_tokens, or right after a token in stop_ids (included).
    on_token is called with each token as soon as it is known.
    """
    _check_prompt(input_ids)
    new: list[int] = []
    while len(new) < max_new_tokens:
        # logits_to_keep=1: only the last position predicts the next token.
        logits = model(input_ids=input_ids, use_cache=False, logits_to_keep=1).logits
        token = int(logits[0, -1].argmax())  # int() also waits for the GPU
        new.append(token)
        if on_token:
            on_token(token)
        if token in stop_ids:
            break
        input_ids = torch.cat([input_ids, input_ids.new_tensor([[token]])], dim=1)
    return new
