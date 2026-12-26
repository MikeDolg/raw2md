"""The join of the detector boxes of one page row at an inline fraction."""

from __future__ import annotations

import types
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from PIL import Image

from ._helpers import Loader

Box = tuple[float, float, float, float]

# Plain lines far below the row under test; their height of 20 sets the scale.
LINES: list[Box] = [(100, y, 700, y + 20) for y in (300, 330, 360, 390, 420)]


@pytest.fixture
def rows(engine: Loader) -> types.ModuleType:
    return engine("surya.detection.rows")


def _quads(boxes: list[Box]) -> np.ndarray:
    return np.array([[[a, b], [c, b], [c, d], [a, d]] for a, b, c, d in boxes], float)


def _join(rows: types.ModuleType, *boxes: Box) -> list[Box]:
    """The frames after the join, without the plain lines, from left to right."""
    quads = rows.join_quads(_quads([*boxes, *LINES]))
    frames = [(*q.min(0).tolist(), *q.max(0).tolist()) for q in quads]
    assert [f for f in frames if f in LINES] == LINES
    return sorted(f for f in frames if f not in LINES)


def test_a_row_with_a_fraction_becomes_one_box(rows: types.ModuleType) -> None:
    joined = _join(
        rows,
        (100, 100, 300, 120),
        (310, 88, 350, 108),
        (310, 112, 350, 132),
        (360, 100, 700, 120),
    )

    assert joined == [(100, 88, 700, 132)]


def test_one_box_over_a_whole_fraction_joins_its_row(rows: types.ModuleType) -> None:
    joined = _join(
        rows, (100, 100, 300, 120), (310, 88, 350, 132), (360, 100, 700, 120)
    )

    assert joined == [(100, 88, 700, 132)]


def test_two_fractions_in_sequence_join_over_the_sign_between_them(
    rows: types.ModuleType,
) -> None:
    joined = _join(
        rows,
        (100, 100, 300, 120),
        (310, 88, 350, 108),
        (310, 112, 350, 132),
        (385, 88, 425, 108),
        (385, 112, 425, 132),
    )

    assert joined == [(100, 88, 425, 132)]


def test_text_far_from_the_fraction_stays_apart(rows: types.ModuleType) -> None:
    number = (660.0, 100.0, 700.0, 120.0)

    joined = _join(
        rows,
        (100, 100, 300, 120),
        (310, 88, 350, 108),
        (310, 112, 350, 132),
        number,
    )

    assert joined == [(100, 88, 350, 132), number]


def test_a_row_that_starts_with_a_fraction_takes_the_free_space_before_it(
    rows: types.ModuleType,
) -> None:
    fraction: list[Box] = [(310, 88, 350, 108), (310, 112, 350, 132)]
    rest = (360.0, 100.0, 700.0, 120.0)

    assert _join(rows, *fraction, rest) == [(290, 88, 700, 132)]
    # The box of another column leaves 15 free, and a space of 4 of them stays.
    column = (100.0, 100.0, 295.0, 120.0)
    assert _join(rows, column, *fraction, rest) == [column, (299, 88, 700, 132)]


def test_an_index_joins_the_line_that_it_follows(rows: types.ModuleType) -> None:
    joined = _join(rows, (100, 100, 300, 120), (302, 112, 312, 124))

    assert joined == [(100, 100, 312, 124)]


def test_a_line_number_in_the_margin_stays_apart(rows: types.ModuleType) -> None:
    number, line = (86.0, 107.0, 96.0, 119.0), (100.0, 100.0, 700.0, 120.0)

    assert _join(rows, number, line) == [number, line]


def test_two_plain_lines_stay_apart(rows: types.ModuleType) -> None:
    lines = [(100.0, 100.0, 700.0, 120.0), (100.0, 122.0, 700.0, 142.0)]

    assert _join(rows, *lines) == lines


def test_two_short_lines_without_a_row_beside_them_stay_apart(
    rows: types.ModuleType,
) -> None:
    lines = [(100.0, 100.0, 250.0, 120.0), (100.0, 122.0, 250.0, 142.0)]

    assert _join(rows, *lines) == lines


def test_two_lines_of_text_in_columns_stay_apart(rows: types.ModuleType) -> None:
    lines = [
        (100.0, 100.0, 170.0, 120.0),
        (100.0, 124.0, 170.0, 144.0),
        (185.0, 100.0, 330.0, 120.0),
        (185.0, 124.0, 325.0, 144.0),
    ]

    assert _join(rows, *lines) == lines


def test_two_fractions_without_a_box_between_them_join(
    rows: types.ModuleType,
) -> None:
    joined = _join(
        rows,
        (100, 88, 130, 108),
        (100, 112, 130, 132),
        (160, 88, 300, 108),
        (160, 112, 300, 132),
    )

    # The free space of the integral sign comes before the first fraction.
    assert joined == [(80, 88, 300, 132)]


def test_a_word_over_the_start_of_a_row_is_no_numerator(
    rows: types.ModuleType,
) -> None:
    word = (100.0, 78.0, 112.0, 96.0)

    joined = _join(
        rows,
        word,
        (100, 100, 190, 120),
        (195, 88, 215, 108),
        (195, 112, 215, 132),
    )

    assert joined == [word, (100, 88, 215, 132)]


def test_a_page_of_turned_text_keeps_its_boxes(rows: types.ModuleType) -> None:
    columns = _quads([(x, 100, x + 20, 100 + 30 * x) for x in (20, 42, 64)])

    assert rows.join_quads(columns).tolist() == columns.tolist()


def test_a_lone_quad_keeps_its_corners(rows: types.ModuleType) -> None:
    slanted = np.array([[[10, 22], [90, 18], [91, 30], [11, 34]]], np.int16)

    assert rows.join_quads(slanted).tolist() == slanted.tolist()


def test_no_quads_give_no_quads(rows: types.ModuleType) -> None:
    empty = np.empty((0, 4, 2))

    assert rows.join_quads(empty) is empty


def test_a_table_crop_keeps_its_boxes_apart(engine: Loader) -> None:
    calls: list[dict[str, Any]] = []

    def detect(**call: Any) -> list[Any]:
        calls.append(call)
        return [SimpleNamespace(bboxes=[]) for _ in call["images"]]

    processor = engine("marker.processors.table").TableProcessor(None, None, detect)
    crop = Image.new("RGB", (200, 100), "white")
    cell = SimpleNamespace(text_lines=None, bbox=[0.0, 0.0, 200.0, 100.0])
    table = SimpleNamespace(cells=[cell])

    processor.needs_ocr([table], [{"ocr_block": True, "table_image": crop}])

    assert calls == [{"images": [crop]}]
