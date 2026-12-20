"""The Table Transformer predictor: one grid per table crop, with its boxes."""

from __future__ import annotations

import contextlib
import sys
import types
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import pytest
from PIL import Image

from ._helpers import Loader

_LABELS = {0: "table", 1: "table column", 2: "table row", 5: "table spanning cell"}


@pytest.fixture
def table_transformer(engine: Loader) -> types.ModuleType:
    return engine("surya.table_rec.table_transformer")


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
class _Tensor:
    images: list[Image.Image]
    moved_to: tuple[Any, ...] = ()

    def to(self, *args: Any) -> _Tensor:
        self.moved_to = args
        return self


@dataclass
class _Processor:
    """Gives the boxes of each crop by its width, as post-processing lists."""

    crops: dict[int, dict[str, list[Any]]]
    batches: list[list[Image.Image]] = field(default_factory=list)
    calls: list[tuple[float, list[tuple[int, int]]]] = field(default_factory=list)

    def __call__(self, images: list[Image.Image], return_tensors: str) -> Any:
        assert return_tensors == "pt"
        self.batches.append(images)
        return {"pixel_values": _Tensor(images), "pixel_mask": _Tensor(images)}

    def post_process_object_detection(
        self, outputs: _Tensor, threshold: float, target_sizes: list[tuple[int, int]]
    ) -> list[dict[str, list[Any]]]:
        self.calls.append((threshold, target_sizes))
        return [self.crops[image.width] for image in outputs.images]


@dataclass
class _Model:
    seen: list[dict[str, _Tensor]] = field(default_factory=list)

    @property
    def config(self) -> Any:
        return types.SimpleNamespace(id2label=_LABELS)

    def __call__(self, pixel_values: _Tensor, pixel_mask: _Tensor) -> _Tensor:
        self.seen.append({"pixel_values": pixel_values, "pixel_mask": pixel_mask})
        return pixel_values


def _crop(*boxes: tuple[int, float, list[float]]) -> dict[str, list[Any]]:
    return {
        "labels": [label for label, _, _ in boxes],
        "scores": [score for _, score, _ in boxes],
        "boxes": [box for _, _, box in boxes],
    }


def _predictor(module: types.ModuleType, processor: _Processor) -> Any:
    predictor = module.TableTransformerPredictor(_Model(), processor, "cuda", "float32")
    predictor.disable_tqdm = True
    return predictor


def test_predictor_returns_one_grid_per_crop_in_order(
    table_transformer: types.ModuleType, fake_torch: None
) -> None:
    processor = _Processor(
        {
            300: _crop(
                (2, 0.9, [5.0, 10.0, 295.0, 50.0]),
                (2, 0.8, [5.0, 55.0, 295.0, 95.0]),
                (1, 0.9, [5.0, 5.0, 140.0, 95.0]),
                (1, 0.9, [150.0, 5.0, 295.0, 95.0]),
                (0, 0.99, [5.0, 5.0, 295.0, 95.0]),
            ),
            200: _crop((5, 0.7, [0.0, 0.0, 200.0, 40.0])),
        }
    )
    predictor = _predictor(table_transformer, processor)
    images = [Image.new("L", (300, 100), "white"), Image.new("RGB", (200, 80))]

    results = predictor(images, batch_size=1)

    assert [len(batch) for batch in processor.batches] == [1, 1]
    assert all(image.mode == "RGB" for b in processor.batches for image in b)
    assert processor.calls == [(0.5, [(100, 300)]), (0.5, [(80, 200)])]
    first, second = results
    assert (len(first.rows), len(first.cols), len(first.cells)) == (2, 2, 4)
    assert first.image_bbox == [0.0, 0.0, 300.0, 100.0]
    assert [(d.label, d.score) for d in first.detections] == [
        ("table row", 0.9),
        ("table row", 0.8),
        ("table column", 0.9),
        ("table column", 0.9),
        ("table", 0.99),
    ]
    assert first.detections[0].bbox == [5.0, 10.0, 295.0, 50.0]
    assert (len(second.rows), len(second.cols), len(second.cells)) == (1, 1, 1)
    assert [d.label for d in second.detections] == ["table spanning cell"]


def test_predictor_reads_a_batch_on_the_device(
    table_transformer: types.ModuleType, fake_torch: None
) -> None:
    processor = _Processor({120: _crop(), 90: _crop()})
    predictor = _predictor(table_transformer, processor)
    model = predictor.model
    images = [Image.new("RGB", (120, 60)), Image.new("RGB", (90, 60))] * 2

    results = predictor(images, batch_size=3)

    assert [len(batch) for batch in processor.batches] == [3, 1]
    assert [inputs["pixel_values"].moved_to for inputs in model.seen] == [
        ("cuda", "float32")
    ] * 2
    assert [inputs["pixel_mask"].moved_to for inputs in model.seen] == [("cuda",)] * 2
    assert [r.image_bbox[2] for r in results] == [120.0, 90.0, 120.0, 90.0]


def test_predictor_reads_one_crop_at_a_time_by_default(
    table_transformer: types.ModuleType, fake_torch: None
) -> None:
    processor = _Processor({120: _crop(), 90: _crop()})
    predictor = _predictor(table_transformer, processor)

    predictor([Image.new("RGB", (120, 60)), Image.new("RGB", (90, 60))], None)

    assert [len(batch) for batch in processor.batches] == [1, 1]


def test_no_crops_read_nothing(
    table_transformer: types.ModuleType, fake_torch: None
) -> None:
    processor = _Processor({})
    predictor = _predictor(table_transformer, processor)

    assert predictor([]) == []
    assert processor.batches == []


def test_checkpoint_config_loads_in_transformers_5(
    table_transformer: types.ModuleType,
) -> None:
    raw = {"dilation": None, "use_pretrained_backbone": None, "d_model": 256}

    config = table_transformer.checkpoint_config(raw)

    assert config == {
        "dilation": False,
        "use_pretrained_backbone": False,
        "d_model": 256,
    }
    assert raw["dilation"] is None
