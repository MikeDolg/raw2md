"""The PP-OCRv6 text detector: quads of the model to line boxes, one image a time."""

from __future__ import annotations

import contextlib
import sys
import types
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pytest
from PIL import Image, ImageDraw

from ._helpers import Loader


@pytest.fixture
def ppocr(engine: Loader) -> types.ModuleType:
    return engine("surya.detection.ppocr")


@pytest.fixture
def cache_clears(engine: Loader) -> Iterator[list[None]]:
    """A fake torch; each clear of its GPU cache adds an item to the list."""
    clears: list[None] = []
    # Not monkeypatch: its undo would run after `engine` restores the real
    # torch and remove it.
    torch = types.ModuleType("torch")
    torch.inference_mode = contextlib.nullcontext  # type: ignore[attr-defined]
    torch.tensor = np.array  # type: ignore[attr-defined]
    torch.cuda = types.SimpleNamespace(  # type: ignore[attr-defined]
        empty_cache=lambda: clears.append(None)
    )
    sys.modules["torch"] = torch
    try:
        yield clears
    finally:
        del sys.modules["torch"]


@dataclass
class _Map:
    """The probability map of the model, with the type of its values."""

    dtype: str = "float16"

    def float(self) -> _Map:
        return _Map("float32")


@dataclass
class _Pixels:
    images: list[Image.Image]
    moved_to: tuple[Any, ...] = ()
    last_hidden_state: _Map = field(default_factory=_Map)

    def to(self, *args: Any) -> _Pixels:
        self.moved_to = args
        return self


@dataclass
class _Boxes:
    values: Any

    def cpu(self) -> _Boxes:
        return self

    def numpy(self) -> Any:
        return self.values


@dataclass
class _Processor:
    """Gives the quads of each image by its width."""

    quads: dict[int, Any]
    batches: list[list[Image.Image]] = field(default_factory=list)
    resize: list[dict[str, Any]] = field(default_factory=list)
    calls: list[dict[str, Any]] = field(default_factory=list)

    def __call__(
        self, images: list[Image.Image], return_tensors: str, **resize: Any
    ) -> dict[str, _Pixels]:
        assert return_tensors == "pt"
        self.batches.append(images)
        self.resize.append(resize)
        return {"pixel_values": _Pixels(images)}

    def post_process_object_detection(
        self, outputs: _Pixels, target_sizes: Any, **values: Any
    ) -> list[dict[str, _Boxes]]:
        assert outputs.last_hidden_state.dtype == "float32"
        self.calls.append({"target_sizes": target_sizes.tolist(), **values})
        return [
            {"boxes": _Boxes(np.array(self.quads[image.width], np.int16))}
            for image in outputs.images
        ]


@dataclass
class _Model:
    seen: list[_Pixels] = field(default_factory=list)

    def __call__(self, pixel_values: _Pixels) -> _Pixels:
        self.seen.append(pixel_values)
        return pixel_values


def _predictor(module: types.ModuleType, processor: _Processor) -> Any:
    predictor = module.PPOCRDetectionPredictor(_Model(), processor, "cuda", "float32")
    predictor.disable_tqdm = True
    return predictor


def _rect(x0: int, y0: int, x1: int, y1: int) -> list[list[int]]:
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


def _bboxes(result: Any) -> list[list[float]]:
    return [box.bbox for box in result.bboxes]


def test_a_quad_becomes_a_box(ppocr: types.ModuleType) -> None:
    slanted = [[10, 22], [90, 18], [91, 30], [11, 34]]

    result = ppocr.line_result(np.array([slanted], np.int16), (100, 50))

    (box,) = result.bboxes
    assert box.polygon == slanted
    assert box.bbox == [10.0, 18.0, 91.0, 34.0]
    assert box.confidence == 1.0
    assert result.image_bbox == [0.0, 0.0, 100.0, 50.0]


def test_a_box_inside_another_box_goes(ppocr: types.ModuleType) -> None:
    quads = np.array(
        [_rect(10, 10, 90, 30), _rect(20, 12, 40, 28), _rect(10, 28, 90, 48)]
    )

    result = ppocr.line_result(quads, (100, 50))

    assert _bboxes(result) == [[10, 10, 90, 30], [10, 28, 90, 48]]


def test_a_box_ends_at_the_edge_of_the_image(ppocr: types.ModuleType) -> None:
    quads = np.array([_rect(-4, -2, 104, 12), _rect(101, 20, 120, 30)])

    result = ppocr.line_result(quads, (100, 50))

    assert _bboxes(result) == [[0, 0, 100, 12]]


def test_predictor_reads_one_image_at_a_time(
    ppocr: types.ModuleType, cache_clears: list[None]
) -> None:
    processor = _Processor(
        {300: [_rect(5, 5, 200, 20)], 200: [_rect(1, 1, 50, 9), _rect(1, 30, 50, 39)]}
    )
    predictor = _predictor(ppocr, processor)
    images = [Image.new("L", (300, 100), "white"), Image.new("RGB", (200, 80))]

    results = predictor(images, batch_size=8)

    assert [[i.width for i in batch] for batch in processor.batches] == [[300], [200]]
    assert all(image.mode == "RGB" for b in processor.batches for image in b)
    assert [p.moved_to for p in predictor.model.seen] == [("cuda", "float32")] * 2
    assert [_bboxes(r) for r in results] == [
        [[5, 5, 200, 20]],
        [[1, 1, 50, 9], [1, 30, 50, 39]],
    ]
    assert len(cache_clears) == 1


def test_predictor_joins_the_parts_of_a_row_on_request(
    ppocr: types.ModuleType, cache_clears: list[None]
) -> None:
    lines = [_rect(10, y, 290, y + 20) for y in (150, 180, 210, 240)]
    row = [_rect(10, 100, 90, 120), _rect(95, 88, 120, 108), _rect(95, 112, 120, 132)]
    predictor = _predictor(ppocr, _Processor({300: [*row, *lines]}))
    image = Image.new("RGB", (300, 300))

    (apart,), (joined,) = predictor([image]), predictor([image], join_rows=True)

    assert len(apart.bboxes) == 7
    assert sorted(_bboxes(joined)) == [
        [10, 88, 120, 132],
        *([10, y, 290, y + 20] for y in (150, 180, 210, 240)),
    ]


def test_predictor_takes_the_sign_beside_a_line_of_a_page_only(
    ppocr: types.ModuleType, cache_clears: list[None]
) -> None:
    lines = [_rect(40, y, 290, y + 20) for y in (100, 150, 200)]
    predictor = _predictor(ppocr, _Processor({300: lines}))
    image = Image.new("RGB", (300, 300), "white")
    ImageDraw.Draw(image).line([(37, 99), (33, 102), (33, 117), (29, 120)], "black", 2)

    (table,), (page,) = predictor([image]), predictor([image], join_rows=True)

    assert _bboxes(table) == [[40, y, 290, y + 20] for y in (100, 150, 200)]
    moved, *others = _bboxes(page)
    assert 24 <= moved[0] <= 29
    assert moved[1:] == [100, 290, 120]
    assert others == _bboxes(table)[1:]


def test_predictor_takes_the_values_of_the_model_authors(
    ppocr: types.ModuleType, cache_clears: list[None]
) -> None:
    processor = _Processor({300: [_rect(5, 5, 200, 20)]})

    _predictor(ppocr, processor)([Image.new("RGB", (300, 100))])

    assert processor.resize == [{"limit_side_len": 4000, "limit_type": "max"}]
    assert processor.calls == [
        {
            "target_sizes": [[100, 300]],
            "threshold": 0.2,
            "box_threshold": 0.45,
            "unclip_ratio": 1.4,
            "max_candidates": 3000,
        }
    ]


def test_boxes_of_a_side_past_int16_come_back_in_image_pixels(
    ppocr: types.ModuleType, cache_clears: list[None]
) -> None:
    processor = _Processor({1000: [_rect(10, 32000, 200, 32020)]})
    image = Image.new("L", (1000, 2 * 32767))

    (result,) = _predictor(ppocr, processor)([image])

    assert processor.calls[0]["target_sizes"] == [[32767, 500]]
    assert _bboxes(result) == [[20, 64000, 400, 64040]]


def test_an_image_without_text_has_no_boxes(
    ppocr: types.ModuleType, cache_clears: list[None]
) -> None:
    (result,) = _predictor(ppocr, _Processor({300: []}))([Image.new("RGB", (300, 100))])

    assert result.bboxes == []
    assert result.image_bbox == [0.0, 0.0, 300.0, 100.0]


def test_no_images_read_nothing(
    ppocr: types.ModuleType, cache_clears: list[None]
) -> None:
    processor = _Processor({})

    assert _predictor(ppocr, processor)([]) == []
    assert processor.batches == []
