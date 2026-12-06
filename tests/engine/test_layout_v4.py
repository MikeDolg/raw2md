"""The PP-DocLayoutV4 predictor maps, joins, and drops the boxes of a page."""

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

_Box = tuple[float, float, float, float]

_TEXT: _Box = (50.0, 100.0, 550.0, 200.0)
_EQUATION: _Box = (150.0, 300.0, 400.0, 340.0)
_NUMBER: _Box = (480.0, 305.0, 520.0, 335.0)
_TABLE: _Box = (50.0, 400.0, 550.0, 700.0)


def _raw(engine: Loader, label: str, box: _Box, order: int, score: float = 0.9) -> Any:
    x0, y0, x1, y1 = box
    polygon = ((x0, y0), (x1, y0), (x1, y1), (x0, y1))
    return engine("surya.layout.v4").RawBox(label, score, box, polygon, order)


def _page(engine: Loader, raw: list[Any]) -> list[tuple[str, int, list[float]]]:
    boxes = engine("surya.layout.v4").page_boxes(raw)
    return [(box.label, box.position, box.bbox) for box in boxes]


@pytest.mark.parametrize(
    ("v4_class", "label"),
    [
        ("text", "Text"),
        ("abstract", "Text"),
        ("reference", "Text"),
        ("reference_content", "ListItem"),
        ("aside_text", "PageHeader"),
        ("header_image", "PageHeader"),
        ("number", "PageFooter"),
        ("footer_image", "PageFooter"),
        ("doc_title", "SectionHeader"),
        ("paragraph_title", "SectionHeader"),
        ("figure_title", "Caption"),
        ("content", "TableOfContents"),
        ("seal", "Picture"),
        ("chart", "Figure"),
        ("display_formula", "Equation"),
        ("vision_footnote", "Footnote"),
        ("algorithm", "Code"),
    ],
)
def test_class_maps_to_engine_label(engine: Loader, v4_class: str, label: str) -> None:
    assert _page(engine, [_raw(engine, v4_class, _TEXT, 0)]) == [
        (label, 0, list(_TEXT))
    ]


def test_inline_formula_gives_no_box(engine: Loader) -> None:
    raw = [_raw(engine, "inline_formula", _EQUATION, 0), _raw(engine, "text", _TEXT, 1)]
    assert _page(engine, raw) == [("Text", 1, list(_TEXT))]


def test_query_keeps_its_best_label_above_keep_score(engine: Loader) -> None:
    raw = [
        _raw(engine, "text", _TEXT, 0, score=0.5),
        _raw(engine, "paragraph_title", _TEXT, 0, score=0.7),
        _raw(engine, "image", _TABLE, 1, score=0.35),
    ]
    assert _page(engine, raw) == [("SectionHeader", 0, list(_TEXT))]


def test_boxes_follow_reading_order(engine: Loader) -> None:
    raw = [_raw(engine, "text", _TABLE, 7), _raw(engine, "paragraph_title", _TEXT, 2)]
    assert [label for label, _, _ in _page(engine, raw)] == ["SectionHeader", "Text"]


def test_formula_number_grows_equation_of_its_row(engine: Loader) -> None:
    raw = [
        _raw(engine, "display_formula", _EQUATION, 0),
        _raw(engine, "formula_number", _NUMBER, 1),
    ]
    boxes = engine("surya.layout.v4").page_boxes(raw)
    assert [(box.label, box.bbox) for box in boxes] == [
        ("Equation", [150.0, 300.0, 520.0, 340.0])
    ]
    assert boxes[0].polygon == [
        [150.0, 300.0],
        [520.0, 300.0],
        [520.0, 340.0],
        [150.0, 340.0],
    ]


def test_formula_number_joins_nearest_equation(engine: Loader) -> None:
    left: _Box = (50.0, 300.0, 200.0, 340.0)
    raw = [
        _raw(engine, "display_formula", left, 0),
        _raw(engine, "display_formula", _EQUATION, 1),
        _raw(engine, "formula_number", _NUMBER, 2),
    ]
    assert _page(engine, raw) == [
        ("Equation", 0, list(left)),
        ("Equation", 1, [150.0, 300.0, 520.0, 340.0]),
    ]


def test_formula_number_outside_equation_row_is_text(engine: Loader) -> None:
    below: _Box = (480.0, 360.0, 520.0, 390.0)
    raw = [
        _raw(engine, "display_formula", _EQUATION, 0),
        _raw(engine, "formula_number", below, 1),
    ]
    assert _page(engine, raw) == [
        ("Equation", 0, list(_EQUATION)),
        ("Text", 1, list(below)),
    ]


def test_formula_number_without_equation_is_text(engine: Loader) -> None:
    raw = [_raw(engine, "formula_number", _NUMBER, 3), _raw(engine, "text", _TEXT, 1)]
    assert _page(engine, raw) == [
        ("Text", 1, list(_TEXT)),
        ("Text", 3, list(_NUMBER)),
    ]


def test_box_inside_table_drops(engine: Loader) -> None:
    inside: _Box = (60.0, 410.0, 300.0, 500.0)
    # Half of this box lies outside the table.
    across: _Box = (60.0, 650.0, 300.0, 750.0)
    raw = [
        _raw(engine, "table", _TABLE, 0),
        _raw(engine, "text", inside, 1),
        _raw(engine, "text", across, 2),
    ]
    assert _page(engine, raw) == [
        ("Table", 0, list(_TABLE)),
        ("Text", 2, list(across)),
    ]


def test_table_inside_table_stays(engine: Loader) -> None:
    inner: _Box = (60.0, 410.0, 300.0, 500.0)
    raw = [_raw(engine, "table", _TABLE, 0), _raw(engine, "table", inner, 1)]
    assert [label for label, _, _ in _page(engine, raw)] == ["Table", "Table"]


@pytest.mark.parametrize(
    "empty", [(100.0, 100.0, 100.0, 200.0), (100.0, 100.0, 200.0, 100.0)]
)
def test_box_without_width_or_height_drops(engine: Loader, empty: _Box) -> None:
    raw = [_raw(engine, "text", empty, 0), _raw(engine, "text", _TEXT, 1)]
    assert _page(engine, raw) == [("Text", 1, list(_TEXT))]


def test_page_without_boxes_is_empty(engine: Loader) -> None:
    assert _page(engine, []) == []


@dataclass
class _Pixels:
    images: list[Image.Image]
    moved_to: tuple[Any, ...] = ()

    def to(self, *args: Any) -> _Pixels:
        self.moved_to = args
        return self


@dataclass
class _Processor:
    """Returns the boxes of each page by its width, as post-processing lists."""

    pages: dict[int, dict[str, list[Any]]]
    calls: list[list[tuple[int, int]]] = field(default_factory=list)

    def __call__(self, images: list[Image.Image], return_tensors: str) -> Any:
        assert return_tensors == "pt"
        assert all(image.mode == "RGB" for image in images)
        return {"pixel_values": _Pixels(images)}

    def post_process_object_detection(
        self, outputs: _Pixels, threshold: float, target_sizes: list[tuple[int, int]]
    ) -> list[dict[str, list[Any]]]:
        assert threshold == 0.3
        self.calls.append(target_sizes)
        return [self.pages[image.width] for image in outputs.images]


class _Model:
    config = types.SimpleNamespace(
        id2label={0: "text", 1: "paragraph_title", 2: "formula_number"}
    )

    def __call__(self, pixel_values: _Pixels) -> _Pixels:
        return pixel_values


def _result(*boxes: tuple[int, float, _Box, int]) -> dict[str, list[Any]]:
    return {
        "labels": [label for label, _, _, _ in boxes],
        "scores": [score for _, score, _, _ in boxes],
        "boxes": [list(box) for _, _, box, _ in boxes],
        "polygon_points": [
            [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]
            for _, _, (x0, y0, x1, y1), _ in boxes
        ],
        "order_seq": [order for _, _, _, order in boxes],
    }


@pytest.fixture
def fake_torch(engine: Loader) -> Iterator[None]:
    # Not monkeypatch: an autouse fixture sets it up before `engine`, so its
    # undo would run after `engine` restores the real torch and remove it.
    torch = types.ModuleType("torch")
    torch.inference_mode = contextlib.nullcontext  # type: ignore[attr-defined]
    sys.modules["torch"] = torch
    try:
        yield
    finally:
        del sys.modules["torch"]


def test_predictor_returns_one_layout_result_per_page(
    engine: Loader, fake_torch: None
) -> None:
    processor = _Processor(
        {
            600: _result((1, 0.8, _TEXT, 0), (0, 0.9, _TABLE, 1)),
            500: _result((2, 0.9, _NUMBER, 0)),
        }
    )
    predictor = engine("surya.layout.v4").V4LayoutPredictor(
        _Model(), processor, "cpu", "float32"
    )
    predictor.disable_tqdm = True
    images = [Image.new("L", (600, 800), "white"), Image.new("RGB", (500, 700))]

    results = predictor(images, batch_size=1)

    assert processor.calls == [[(800, 600)], [(700, 500)]]
    assert [result.image_bbox for result in results] == [
        [0, 0, 600, 800],
        [0, 0, 500, 700],
    ]
    first = results[0].bboxes
    assert [(box.label, box.position, box.bbox) for box in first] == [
        ("SectionHeader", 0, list(_TEXT)),
        ("Text", 1, list(_TABLE)),
    ]
    assert first[0].polygon == [
        [50.0, 100.0],
        [550.0, 100.0],
        [550.0, 200.0],
        [50.0, 200.0],
    ]
    assert first[0].top_k == {"SectionHeader": 0.8}
    assert first[0].confidence == 0.8
    assert [(box.label, box.bbox) for box in results[1].bboxes] == [
        ("Text", list(_NUMBER))
    ]


def test_predictor_moves_pixels_to_its_device(engine: Loader, fake_torch: None) -> None:
    processor = _Processor({600: _result()})
    seen: list[_Pixels] = []

    class _Recorder(_Model):
        def __call__(self, pixel_values: _Pixels) -> _Pixels:
            seen.append(pixel_values)
            return pixel_values

    predictor = engine("surya.layout.v4").V4LayoutPredictor(
        _Recorder(), processor, "cuda", "float32"
    )
    predictor.disable_tqdm = True

    results = predictor([Image.new("RGB", (600, 800))])

    assert [pixels.moved_to for pixels in seen] == [("cuda", "float32")]
    assert [result.bboxes for result in results] == [[]]


def test_predictor_without_images_returns_nothing(engine: Loader) -> None:
    predictor = engine("surya.layout.v4").V4LayoutPredictor(
        _Model(), _Processor({}), "cpu", "float32"
    )
    predictor.disable_tqdm = True
    assert predictor([]) == []
