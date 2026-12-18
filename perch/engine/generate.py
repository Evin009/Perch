"""Perch's own greedy generate loop.

Greedy: always take the most likely next token, so the same email always gives
the same answer.

greedy_no_cache is the simple version. Every step reads the whole text again,
prompt included, to produce one token. It is slow on purpose: it is the "before"
number for the cache in task 2.3.
"""

from collections.abc import Callable, Collection

import torch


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
    if input_ids.ndim != 2 or input_ids.shape[0] != 1 or input_ids.shape[1] == 0:
        raise ValueError(f"expected one non-empty prompt, got shape {tuple(input_ids.shape)}")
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
