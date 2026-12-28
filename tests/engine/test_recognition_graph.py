"""The CUDA graph decoder of the recognition predictor: which reads it takes."""

from __future__ import annotations

import ast
import contextlib
import importlib.util
import logging
import sys
import types
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from ._helpers import Loader

_STOP = 9
# The model calls these on the cache only outside a decode step of the graph:
# in the prefill and in `generate`.
_OUTSIDE_THE_STEP = {
    "get_recurrent_states_to_keep",
    "get_seq_length",
    "update_conv_state",
}


@pytest.fixture
def graph(engine: Loader) -> types.ModuleType:
    return engine("surya.recognition.graph")


@pytest.fixture
def xiaomi(engine: Loader) -> types.ModuleType:
    return engine("surya.recognition.xiaomi")


@pytest.fixture
def fake_torch(engine: Loader) -> Iterator[None]:
    # Not monkeypatch: its undo would run after `engine` restores the real
    # torch and remove it.
    torch = types.ModuleType("torch")
    torch.inference_mode = contextlib.nullcontext  # type: ignore[attr-defined]
    sys.modules["torch"] = torch
    try:
        yield
    finally:
        del sys.modules["torch"]


@dataclass
class _Model:
    """Answers each call with its first new token, then the stop token."""

    first: int = 5
    calls: list[dict[str, Any]] = field(default_factory=list)
    generation_config: Any = field(
        default_factory=lambda: SimpleNamespace(eos_token_id=[_STOP])
    )
    model: Any = field(default_factory=SimpleNamespace)
    config: Any = field(
        default_factory=lambda: SimpleNamespace(
            text_config=SimpleNamespace(
                layer_types=["linear_attention", "full_attention"]
            )
        )
    )

    def generate(self, input_ids: Any, **options: Any) -> Any:
        self.calls.append(options)
        new = np.full((input_ids.shape[0], 1), self.first)
        sequences = np.concatenate([input_ids, new], axis=1)
        if options.get("return_dict_in_generate"):
            return SimpleNamespace(sequences=sequences, cache=_Cache())
        return np.concatenate([sequences, np.full_like(new, _STOP)], axis=1)


class _Cache:
    """One linear attention layer and one full attention layer."""

    def __init__(self) -> None:
        state = np.zeros((1, 2, 4, 3))
        self.layers = [SimpleNamespace(), SimpleNamespace(keys=state, values=state)]

    def get_conv_state(self, index: int) -> Any:
        return np.zeros((1, 6, 4))

    def get_recurrent_state(self, index: int) -> Any:
        return np.zeros((1, 2, 3, 3))


def _inputs(batch: int = 1, length: int = 100) -> dict[str, Any]:
    return {"input_ids": np.zeros((batch, length), dtype=int)}


def _predictor(
    xiaomi: types.ModuleType, device: str = "cuda", **options: Any
) -> tuple[Any, _Model]:
    model = _Model()
    tokenizer = SimpleNamespace(pad_token_id=0, eos_token_id=_STOP)
    processor = SimpleNamespace(tokenizer=tokenizer)
    return xiaomi.XiaomiRecognitionPredictor(model, processor, device, **options), model


def _graph_reads(predictor: Any, monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Replace the graph decode; the list collects the bucket of each read."""
    sizes: list[int] = []

    def decode(inputs: Any, size: int, limit: int) -> str:
        sizes.append(size)
        return "graph"

    monkeypatch.setattr(predictor.decoder, "_decode", decode)
    return sizes


def _cache_api_of_the_model() -> set[str]:
    """The attributes that the Qwen3.5 source reads from its `cache`.

    The source is parsed, not imported: the model module needs torch.
    """
    spec = importlib.util.find_spec("transformers")
    assert spec is not None
    assert spec.origin is not None
    source = Path(spec.origin).parent / "models" / "qwen3_5" / "modeling_qwen3_5.py"
    return {
        node.attr
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8")))
        if isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "cache"
    }


def test_the_buffers_have_the_cache_api_that_a_decode_step_calls(
    graph: types.ModuleType,
) -> None:
    called = _cache_api_of_the_model()

    # A renamed parameter would leave the set empty and the check blind.
    assert called >= _OUTSIDE_THE_STEP | {"get_conv_state", "update"}
    assert called - _OUTSIDE_THE_STEP - set(dir(graph._Buffers)) == set()


@pytest.mark.parametrize(
    ("batch", "length", "limit", "size"),
    [
        (1, 100, 768, 1024),
        (1, 256, 768, 1024),
        (1, 257, 768, 2048),
        (1, 1280, 768, 2048),
        (1, 1281, 768, None),
        (1, 900, 40, 1024),
        (2, 100, 768, None),
        (1, 100, 1, None),
    ],
)
def test_a_read_takes_the_shortest_bucket_that_holds_it(
    graph: types.ModuleType, batch: int, length: int, limit: int, size: int | None
) -> None:
    assert graph.bucket(batch, length, limit) == size


@pytest.mark.parametrize(
    ("device", "options"), [("cpu", {}), ("cuda", {"graph": False})]
)
def test_the_graph_needs_cuda_and_stays_off_on_request(
    xiaomi: types.ModuleType, device: str, options: dict[str, Any]
) -> None:
    predictor, model = _predictor(xiaomi, device, **options)

    predictor.generate(_inputs(), 768)

    assert predictor.decoder is None
    assert model.calls == [
        {"max_new_tokens": 768, "do_sample": False, "use_cache": True}
    ]


def test_a_greedy_read_of_one_crop_goes_to_the_graph(
    xiaomi: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    predictor, model = _predictor(xiaomi, "cuda:0")
    sizes = _graph_reads(predictor, monkeypatch)

    short = predictor.generate(_inputs(length=100), 768)
    long = predictor.generate(_inputs(length=1000), 768)

    assert (short, long) == ("graph", "graph")
    assert sizes == [1024, 2048]
    assert model.calls == []


@pytest.mark.parametrize(
    ("inputs", "options"),
    [
        (_inputs(batch=2), {}),
        (_inputs(length=1281), {}),
        (_inputs(), {"repetition_penalty": 1.1}),
    ],
    ids=["batch", "length", "option"],
)
def test_other_reads_go_to_generate(
    xiaomi: types.ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    inputs: dict[str, Any],
    options: dict[str, Any],
) -> None:
    predictor, model = _predictor(xiaomi)
    sizes = _graph_reads(predictor, monkeypatch)

    predictor.generate(inputs, 768, **options)

    assert sizes == []
    assert model.calls == [
        {"max_new_tokens": 768, "do_sample": False, "use_cache": True, **options}
    ]


def test_a_read_that_ends_at_its_first_token_needs_no_graph(
    graph: types.ModuleType,
) -> None:
    model = _Model(first=_STOP)
    decoder = graph.GraphDecoder(model)

    out = decoder.generate(_inputs(length=4), 768)

    assert out.tolist() == [[0, 0, 0, 0, _STOP]]
    assert decoder._graphs == {}


def _break_model(model: _Model) -> None:
    model.model = SimpleNamespace(rope_deltas=np.zeros((1, 1)))
    model.lm_head = object()  # type: ignore[attr-defined]


def _break_cache(model: _Model) -> None:
    model.model = SimpleNamespace(language_model=object(), rope_deltas=np.zeros((1, 1)))
    model.lm_head = object()  # type: ignore[attr-defined]
    model.config.text_config.layer_types = ["full_attention"] * 2


@pytest.mark.parametrize("damage", [_break_model, _break_cache])
def test_a_failed_api_check_turns_the_graph_off_with_one_log_record(
    xiaomi: types.ModuleType,
    fake_torch: None,
    caplog: pytest.LogCaptureFixture,
    damage: Any,
) -> None:
    predictor, model = _predictor(xiaomi)
    damage(model)

    with caplog.at_level(logging.WARNING, logger="surya"):
        first = predictor.generate(_inputs(), 768)
        second = predictor.generate(_inputs(), 768)

    assert first.tolist() == second.tolist() == [[0] * 100 + [5, _STOP]]
    assert predictor.decoder.off
    plain = {"max_new_tokens": 768, "do_sample": False, "use_cache": True}
    # The prefill of the first read, then `generate` for each read.
    assert model.calls[1:] == [plain, plain]
    assert len(caplog.records) == 1
    assert "CUDA graph" in caplog.records[0].getMessage()


def test_a_failed_capture_turns_the_graph_off(
    xiaomi: types.ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    predictor, model = _predictor(xiaomi)

    def capture(cache: Any, size: int) -> Any:
        raise RuntimeError("operation not permitted when stream is capturing")

    monkeypatch.setattr(predictor.decoder, "_build", capture)

    with caplog.at_level(logging.WARNING, logger="surya"):
        predictor.generate(_inputs(), 768)
        predictor.generate(_inputs(), 768)

    assert predictor.decoder.off
    assert len(model.calls) == 3
    assert model.calls[0]["return_dict_in_generate"] is True
    assert ["stream is capturing" in r.getMessage() for r in caplog.records] == [True]


def test_a_failed_second_capture_drops_the_first_graph_and_the_buffers(
    xiaomi: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    predictor, _ = _predictor(xiaomi)
    decoder = predictor.decoder
    decoder._graphs[1024] = object()
    decoder._buffers = object()
    decoder._pool = object()

    def capture(cache: Any, size: int) -> Any:
        raise RuntimeError("out of memory")

    monkeypatch.setattr(decoder, "_build", capture)

    predictor.generate(_inputs(length=1000), 768)

    assert decoder.off
    assert decoder._graphs == {}
    assert decoder._buffers is None
    assert decoder._pool is None
