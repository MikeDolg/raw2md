"""The detector boxes of an OCR page run row by row, each row from the left."""

from __future__ import annotations

from collections.abc import Sequence

from ._helpers import Loader


def _order(engine: Loader, *frames: Sequence[float]) -> list[list[float]]:
    box = engine("marker.schema.polygon").PolygonBox
    boxes = [box.from_bbox(list(frame)) for frame in frames]
    sort_rows = engine("marker.builders.line").sort_rows
    return [line.bbox for line in sort_rows(boxes)]


def test_boxes_of_a_row_run_from_the_left(engine: Loader) -> None:
    number = [40.0, 106.0, 90.0, 122.0]
    formula = [120.0, 98.0, 400.0, 128.0]

    assert _order(engine, formula, number) == [number, formula]


def test_next_line_does_not_join_the_row(engine: Loader) -> None:
    upper = [200.0, 100.0, 400.0, 118.0]
    lower = [40.0, 119.0, 190.0, 137.0]

    assert _order(engine, lower, upper) == [upper, lower]


def test_tilted_row_stays_one_row(engine: Loader) -> None:
    left = [40.0, 108.0, 190.0, 126.0]
    middle = [200.0, 104.0, 350.0, 122.0]
    right = [360.0, 101.0, 510.0, 119.0]

    assert _order(engine, right, middle, left) == [left, middle, right]


def test_each_column_keeps_its_order(engine: Loader) -> None:
    left = [[40.0, top, 280.0, top + 18.0] for top in (100.0, 120.0, 140.0)]
    right = [[320.0, top, 560.0, top + 18.0] for top in (104.0, 124.0, 144.0)]

    order = _order(engine, *right, *left)

    assert order == [box for pair in zip(left, right, strict=True) for box in pair]


def test_script_inside_a_line_box_follows_the_line(engine: Loader) -> None:
    line = [40.0, 100.0, 400.0, 126.0]
    script = [300.0, 102.0, 316.0, 114.0]

    assert _order(engine, script, line) == [line, script]


def test_small_print_below_large_text_keeps_its_lines(engine: Loader) -> None:
    body = [[40.0, top, 400.0, top + 30.0] for top in (100.0, 140.0, 180.0)]
    upper = [60.0, 300.0, 400.0, 307.0]
    lower = [40.0, 308.0, 200.0, 315.0]

    assert _order(engine, *body, lower, upper) == [*body, upper, lower]


def test_page_without_boxes_has_no_rows(engine: Loader) -> None:
    assert _order(engine) == []
