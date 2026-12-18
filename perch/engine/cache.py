"""Perch's own cache for Qwen 3.5: what the model remembers between tokens.

Without it, every new token means reading the whole email again. Qwen 3.5 mixes
two kinds of layers, and each remembers in its own way:

  full attention (6 layers)     keys and values of every past token. Grows with
                                the text, so the space is reserved up front.
  linear attention (18 layers)  a fixed-size summary of everything so far
                                (recurrent state), plus the last few inputs of a
                                small convolution. Same size for any length.

The transformers model calls the get_/update_ methods below from inside its
layers. One cache belongs to one prompt: make a new one for each email.
"""

import torch


class HybridCache:
    def __init__(self, config, max_length: int):
        self.max_length = max_length
        self.length = 0  # tokens fully processed; the engine moves it with advance()
        n = config.num_hidden_layers
        self._keys: list[torch.Tensor | None] = [None] * n
        self._values: list[torch.Tensor | None] = [None] * n
        self._conv: list[torch.Tensor | None] = [None] * n
        self._recurrent: list[torch.Tensor | None] = [None] * n

    def advance(self, n_tokens: int) -> None:
        """Call once after each model step, when every layer has been updated."""
        self.length += n_tokens

    def get_seq_length(self, *_) -> int:
        """The model uses this as the position of the next token."""
        return self.length

    # ---- full attention ---------------------------------------------------

    def update(self, keys, values, layer: int, **_):
        """Add the new tokens (batch, heads, tokens, dim), return all of them so far."""
        end = self.length + keys.shape[2]
        if end > self.max_length:
            raise ValueError(f"cache is full: {end} tokens, room for {self.max_length}")
        if self._keys[layer] is None:
            b, h, _, d = keys.shape
            self._keys[layer] = keys.new_empty(b, h, self.max_length, d)
            self._values[layer] = values.new_empty(b, h, self.max_length, d)
        self._keys[layer][:, :, self.length:end] = keys
        self._values[layer][:, :, self.length:end] = values
        return self._keys[layer][:, :, :end], self._values[layer][:, :, :end]

    # ---- linear attention -------------------------------------------------

    def get_conv_state(self, layer: int, state_idx: int = 0):
        return self._conv[layer]

    def update_conv_state(self, inputs, layer: int, state_idx: int = 0, conv_kernel_size: int = 4):
        """Keep the last kernel - 1 inputs (batch, channels, tokens) for the next step."""
        keep = conv_kernel_size - 1
        old = self._conv[layer]
        joined = inputs if old is None else torch.cat([old, inputs], dim=-1)
        # Left-pad with zeros when the text is shorter than the window. clone() lets
        # the big prompt tensor be freed instead of being kept alive by a small view.
        missing = max(0, keep - joined.shape[-1])
        self._conv[layer] = torch.nn.functional.pad(joined[..., -keep:], (missing, 0)).clone()
        return joined

    def is_recording_past(self, layer: int) -> bool:
        return False  # we never rewind, so single-token steps may update in place

    def increase_count(self, layer: int, state_idx: int = 0) -> None:
        pass  # the length is counted once per step, in advance()

    def get_recurrent_state(self, layer: int, state_idx: int = 0):
        return self._recurrent[layer]

    def update_recurrent_state(self, state, layer: int, state_idx: int = 0, **_):
        self._recurrent[layer] = state
        return state

    def get_recurrent_states_to_keep(self, layer: int) -> int:
        return 0  # no rewinding, so only the latest state matters

    # ---- info -------------------------------------------------------------

    def size_bytes(self) -> int:
        held = [*self._keys, *self._values, *self._conv, *self._recurrent]
        return sum(t.numel() * t.element_size() for t in held if t is not None)
