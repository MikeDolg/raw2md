"""A CUDA graph for the greedy decode of one recognition read.

`generate` launches each kernel of a decode step from Python, and for a model
of this size the launches bound the step. A CUDA graph replays the whole step
as one launch. The image, the prefill, and the first token stay with
`generate`; the graph holds one step of the language model, the head, the
argmax, and the next position. The cache moves into buffers of a fixed size:
the keys and values of the full attention layers, and the convolution and
recurrent states of the linear attention layers.

The graph uses the internal cache API of the Qwen3.5 model in transformers 5.
A model or a cache without that API, or a failed capture, turns the graph off
for the process, and `generate` reads every crop.
"""

from __future__ import annotations

import logging
from typing import Any

# The logger of surya by name: its module imports torch.
logger = logging.getLogger("surya")

# One graph per buffer length; a buffer holds the input and the new tokens of
# a read. The crop inputs of the engine stay under 1300 tokens, and most under
# 260; a longer input, or a larger token limit, reads with `generate`.
BUCKETS = (1024, 2048)
# Steps run before a capture, so that each kernel and its workspace exist.
WARMUP_STEPS = 3
FULL_ATTENTION = "full_attention"
LINEAR_ATTENTION = "linear_attention"


class GraphError(Exception):
    """The model or its cache lacks a part of the API that the graph uses."""


def bucket(batch: int, length: int, limit: int) -> int | None:
    """The buffer length for a read of `length` input tokens, or None.

    The graph reads one crop at a time, and at least two new tokens: the
    first comes from `generate`.
    """
    if batch != 1 or limit < 2:
        return None
    return next((size for size in BUCKETS if length + limit <= size), None)


class _Buffers:
    """The decode cache in fixed buffers, with the cache API that the model calls.

    The keys and values have room for `capacity` tokens; a graph of a shorter
    bucket attends to the first `view` of them only.
    """

    def __init__(self, cache: Any, layer_types: list[str], capacity: int) -> None:
        import torch

        self.view = capacity
        self.slots: dict[int, tuple[Any, Any]] = {}
        for index, kind in enumerate(layer_types):
            if kind == FULL_ATTENTION:
                keys = cache.layers[index].keys
                shape = (*keys.shape[:2], capacity, keys.shape[3])
                self.slots[index] = (keys.new_zeros(shape), keys.new_zeros(shape))
            else:
                self.slots[index] = (
                    torch.zeros_like(cache.get_conv_state(index)),
                    torch.zeros_like(cache.get_recurrent_state(index)),
                )
        self.full = {i for i, kind in enumerate(layer_types) if kind == FULL_ATTENTION}
        self.position = torch.zeros(1, dtype=torch.long, device=self.device)

    @property
    def device(self) -> Any:
        return next(iter(self.slots.values()))[0].device

    def load(self, cache: Any, length: int) -> None:
        """Copy the prefill cache of a read of `length` tokens."""
        self.position.fill_(length)
        for index, (first, second) in self.slots.items():
            if index in self.full:
                first[:, :, :length].copy_(cache.layers[index].keys)
                second[:, :, :length].copy_(cache.layers[index].values)
            else:
                first.copy_(cache.get_conv_state(index))
                second.copy_(cache.get_recurrent_state(index))

    def update(
        self, keys: Any, values: Any, layer_idx: int, *args: Any, **kwargs: Any
    ) -> tuple[Any, Any]:
        stored_keys, stored_values = self.slots[layer_idx]
        stored_keys.index_copy_(2, self.position, keys)
        stored_values.index_copy_(2, self.position, values)
        return stored_keys[:, :, : self.view], stored_values[:, :, : self.view]

    def get_conv_state(self, layer_idx: int, state_idx: int = 0) -> Any:
        return self.slots[layer_idx][0]

    def get_recurrent_state(self, layer_idx: int, state_idx: int = 0) -> Any:
        return self.slots[layer_idx][1]

    def update_recurrent_state(
        self, state: Any, layer_idx: int, *args: Any, **kwargs: Any
    ) -> Any:
        return self.slots[layer_idx][1].copy_(state)

    def is_recording_past(self, layer_idx: int) -> bool:
        return False

    def increase_count(self, layer_idx: int, state_idx: int = 0) -> None:
        """Count nothing: `position` holds the length of the read."""


class GraphDecoder:
    """Decodes a greedy read of one crop by CUDA graph replays.

    `generate` returns the output ids that `model.generate` would return for
    the same read, or None for a read that the graph does not take.
    """

    def __init__(self, model: Any) -> None:
        self.model = model
        self.off = False
        eos = model.generation_config.eos_token_id
        self.stop_ids = set(eos) if isinstance(eos, list) else {eos}
        self._graphs: dict[int, Any] = {}
        self._buffers: _Buffers | None = None
        self._token: Any = None
        self._position: Any = None
        self._range: Any = None
        self._stream: Any = None
        self._pool: Any = None

    def generate(self, inputs: Any, limit: int) -> Any | None:
        """The output ids of the read of `inputs`, at most `limit` new tokens."""
        batch, length = inputs["input_ids"].shape
        size = bucket(batch, length, limit)
        if self.off or size is None:
            return None
        return self._decode(inputs, size, limit)

    def _decode(self, inputs: Any, size: int, limit: int) -> Any | None:
        first = self.model.generate(
            **inputs,
            max_new_tokens=1,
            do_sample=False,
            use_cache=True,
            return_dict_in_generate=True,
        )
        if int(first.sequences[0, -1]) in self.stop_ids:
            return first.sequences
        graph = self._graphs.get(size)
        if graph is None:
            try:
                graph = self._build(first.cache, size)
            except (GraphError, AttributeError, TypeError, RuntimeError) as error:
                # A capture fails as a RuntimeError of CUDA; a changed cache
                # API fails the warm-up steps as an attribute or type error.
                self._turn_off(error)
                return None
            self._graphs[size] = graph
        return self._replay(graph, first, inputs["input_ids"].shape[1], limit)

    def _turn_off(self, error: Exception) -> None:
        """Stop the graphs and drop their memory, so `generate` can use it."""
        self.off = True
        logger.warning("The CUDA graph of the recognition is off: %s", error)
        self._graphs.clear()
        self._buffers = None
        self._token = self._position = self._range = None
        self._stream = self._pool = None

    def _check(self, cache: Any) -> list[str]:
        """The layer types of the model, once its cache API is checked."""
        model = getattr(self.model, "model", None)
        for owner, name in (
            (model, "language_model"),
            (model, "rope_deltas"),
            (self.model, "lm_head"),
        ):
            if getattr(owner, name, None) is None:
                raise GraphError(f"the model has no {name}")
        layer_types = list(
            getattr(getattr(self.model.config, "text_config", None), "layer_types", [])
        )
        layers = getattr(cache, "layers", [])
        if not layer_types or len(layers) != len(layer_types):
            raise GraphError("the cache does not match the layers of the model")
        for index, kind in enumerate(layer_types):
            if kind == FULL_ATTENTION:
                parts = [
                    getattr(layers[index], name, None) for name in ("keys", "values")
                ]
            elif kind == LINEAR_ATTENTION:
                parts = [
                    getattr(cache, name, lambda _: None)(index)
                    for name in ("get_conv_state", "get_recurrent_state")
                ]
            else:
                raise GraphError(f"layer {index} has the type {kind}")
            if any(getattr(part, "ndim", 0) < 3 for part in parts):
                raise GraphError(f"the cache holds no state of layer {index}")
        return layer_types

    def _build(self, cache: Any, size: int) -> Any:
        import torch

        if self._buffers is None:
            self._buffers = _Buffers(cache, self._check(cache), BUCKETS[-1])
            device = self._buffers.device
            self._token = torch.zeros((1, 1), dtype=torch.long, device=device)
            self._position = torch.zeros((3, 1, 1), dtype=torch.long, device=device)
            self._range = torch.arange(BUCKETS[-1], device=device)
            self._stream = torch.cuda.Stream(device)
        buffers = self._buffers
        # The warm-up writes the start of the buffers; a read loads them anew.
        buffers.position.zero_()
        self._position.zero_()
        self._token.zero_()
        stream = self._stream
        stream.wait_stream(torch.cuda.current_stream(buffers.device))
        with torch.cuda.stream(stream):
            for _ in range(WARMUP_STEPS):
                self._step(buffers, size)
        torch.cuda.current_stream(buffers.device).wait_stream(stream)
        graph = torch.cuda.CUDAGraph()
        # The graphs share one memory pool: they never run at the same time,
        # and every tensor that outlives a step lives outside the pool.
        with torch.cuda.graph(graph, pool=self._pool, stream=stream):
            self._step(buffers, size)
        if self._pool is None:
            self._pool = graph.pool()
        return graph

    def _step(self, buffers: _Buffers, size: int) -> None:
        buffers.view = size
        mask = (self._range[:size] <= buffers.position).view(1, 1, 1, size)
        out = self.model.model.language_model(
            input_ids=self._token,
            position_ids=self._position,
            attention_mask={FULL_ATTENTION: mask, LINEAR_ATTENTION: None},
            cache=buffers,
            use_cache=True,
        )
        self._token.copy_(self.model.lm_head(out.last_hidden_state).argmax(-1))
        buffers.position.add_(1)
        self._position.add_(1)

    def _replay(self, graph: Any, first: Any, length: int, limit: int) -> Any:
        import torch

        buffers = self._buffers
        if buffers is None:
            raise GraphError("no graph is built")
        buffers.load(first.cache, length)
        # The rotary position of the next token: its text position plus the
        # offset that the image tokens give.
        self._position.copy_((self.model.model.rope_deltas + length).reshape(1, 1, 1))
        sequences = first.sequences
        self._token.fill_(int(sequences[0, -1]))
        tokens: list[int] = []
        for _ in range(limit - 1):
            graph.replay()
            token = int(self._token.item())
            tokens.append(token)
            if token in self.stop_ids:
                break
        return torch.cat((sequences, sequences.new_tensor([tokens])), dim=1)
