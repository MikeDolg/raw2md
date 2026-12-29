"""The column borders of a table on an OCR page, moved off the printed words.

The table model can put a border through a word, and each cell then reads its
own part of it. The words come from the image: the box of a detected line runs
over the gaps between them. A border that cuts no word stays in place.
"""

from __future__ import annotations

from itertools import pairwise
from typing import Any

import pytest
from PIL import Image, ImageDraw

from ._helpers import Loader

_SIZE = (400, 200)
_HEIGHT = 24
# Tops of the text lines, two in each of the two rows of the grid.
_TOPS = (12, 60, 112, 160)


class _Page:
    """A table crop with its detected lines and the boxes of the model."""

    def __init__(self, *borders: float) -> None:
        self.image = Image.new("RGB", _SIZE, "white")
        self.lines: list[list[float]] = []
        edges = [0.0, *borders, float(_SIZE[0])]
        self.boxes = [
            ("table row", [0.0, 0.0, 400.0, 100.0]),
            ("table row", [0.0, 100.0, 400.0, 200.0]),
            *(("table column", [x0, 0.0, x1, 200.0]) for x0, x1 in pairwise(edges)),
        ]

    def line(self, top: int, *words: tuple[int, int]) -> None:
        """One detected line over `words`, each given by its left and right edge."""
        draw = ImageDraw.Draw(self.image)
        for left, right in words:
            # Letters: upright strokes of 4 px with gaps of 4 px.
            for x in range(left, right, 8):
                draw.rectangle([x, top + 2, x + 3, top + _HEIGHT - 3], fill="black")
        self.lines.append([words[0][0], top, words[-1][1], top + _HEIGHT])

    def dots(self, left: int, right: int, top: int) -> None:
        draw = ImageDraw.Draw(self.image)
        for x in range(left, right, 7):
            draw.rectangle([x, top + 18, x + 2, top + 20], fill="black")

    def rule(self, x: int, top: int, bottom: int) -> None:
        ImageDraw.Draw(self.image).rectangle([x, top, x + 1, bottom], fill="black")


def _grid(engine: Loader, page: _Page) -> Any:
    schema = engine("surya.table_rec.schema")
    detections = [
        schema.TableDetection(label=label, score=0.9, bbox=bbox)
        for label, bbox in page.boxes
    ]
    return engine("surya.table_rec.grid").build_grid(detections, _SIZE)


def _read(engine: Loader, page: _Page, table: Any, ocr_block: bool = True) -> Any:
    """The table after the step of the processor that prepares its cells."""
    schema = engine("surya.detection.schema")
    polygon_box = engine("surya.common.polygon").PolygonBox
    detected = schema.TextDetectionResult(
        bboxes=[polygon_box(polygon=line) for line in page.lines],
        image_bbox=[0, 0, *_SIZE],
    )
    processor = engine("marker.processors.table").TableProcessor(
        None, None, lambda images: [detected for _ in images]
    )
    tables = [table]
    ocr_tables, _, _ = processor.needs_ocr(
        tables, [{"ocr_block": ocr_block, "table_image": page.image}]
    )
    # The text goes into the tables of the first list, the cells come from the
    # second one.
    assert ocr_tables == (tables if ocr_block else [])
    return tables[0]


def _borders(table: Any) -> list[float]:
    return [col.bbox[2] for col in table.cols[:-1]]


def test_a_border_moves_to_the_near_edge_of_the_word_that_it_cuts(
    engine: Loader,
) -> None:
    page = _Page(200)
    for top in _TOPS:
        # The last stroke of the first word ends at x = 220.
        page.line(top, (120, 220), (280, 340))

    table = _read(engine, page, _grid(engine, page))

    assert _borders(table) == [220]
    assert [(c.row_id, c.col_id) for c in table.cells] == [
        (0, 0),
        (0, 1),
        (1, 0),
        (1, 1),
    ]


def test_a_border_takes_the_point_that_cuts_the_fewest_words(engine: Loader) -> None:
    page = _Page(200)
    # The first words start left of the center of their column, so no point
    # between the centers is free. The near edge at x = 188 cuts two of them.
    page.line(_TOPS[0], (64, 220))
    page.line(_TOPS[1], (64, 220))
    page.line(_TOPS[2], (188, 340))

    assert _borders(_read(engine, page, _grid(engine, page))) == [220]


def test_a_border_between_two_words_avoids_a_value_of_two_words(
    engine: Loader,
) -> None:
    page = _Page(200)
    page.line(_TOPS[0], (184, 216))
    # The near edge of the cut word lies in the gap of this value, which is
    # wider than a gap of words and narrower than a gap of values.
    page.line(_TOPS[1], (120, 180), (192, 260))

    assert _borders(_read(engine, page, _grid(engine, page))) == [260]


def test_a_cut_border_goes_to_the_printed_rule(engine: Loader) -> None:
    page = _Page(200)
    for top in _TOPS:
        page.line(top, (120, 220), (280, 340))
    page.rule(250, 0, 199)

    assert _borders(_read(engine, page, _grid(engine, page))) == [
        pytest.approx(250.5, abs=1)
    ]


def test_a_border_that_cuts_no_word_stays_beside_a_rule(engine: Loader) -> None:
    page = _Page(200)
    for top in _TOPS:
        page.line(top, (100, 180), (280, 340))
    page.rule(250, 0, 199)
    table = _grid(engine, page)

    assert _read(engine, page, table) is table


def test_a_short_stroke_is_no_rule(engine: Loader) -> None:
    page = _Page(200)
    for top in _TOPS:
        page.line(top, (120, 220), (280, 340))
    page.rule(250, 40, 60)

    assert _borders(_read(engine, page, _grid(engine, page))) == [220]


def test_dot_leaders_are_no_word(engine: Loader) -> None:
    page = _Page(200)
    for top in _TOPS:
        page.line(top, (20, 100), (340, 380))
        page.dots(104, 336, top)
    table = _grid(engine, page)

    assert _read(engine, page, table) is table


def test_a_narrow_column_keeps_its_borders(engine: Loader) -> None:
    page = _Page(180, 220)
    for top in _TOPS:
        page.line(top, (60, 160))
        page.line(top, (188, 212))
        page.line(top, (240, 340))
    table = _grid(engine, page)

    assert _read(engine, page, table) is table


def test_a_word_of_a_merged_cell_moves_no_border(engine: Loader) -> None:
    page = _Page(200)
    page.boxes.append(("table spanning cell", [0.0, 0.0, 400.0, 100.0]))
    page.line(_TOPS[0], (120, 280))
    page.line(_TOPS[2], (60, 180), (240, 340))
    table = _grid(engine, page)

    assert _read(engine, page, table) is table


def test_a_merged_cell_keeps_its_columns_when_a_border_moves(engine: Loader) -> None:
    page = _Page(100, 200)
    # The box holds the centers of the first two columns, at 50 and 150, and
    # not the center at 170 that the second column gets.
    page.boxes.append(("table spanning cell", [0.0, 0.0, 160.0, 100.0]))
    page.line(_TOPS[2], (20, 60), (124, 244))

    table = _read(engine, page, _grid(engine, page))

    assert _borders(table) == [100, 240]
    assert [(c.row_id, c.col_id, c.colspan) for c in table.cells][:2] == [
        (0, 0, 2),
        (0, 2, 1),
    ]


def test_a_table_with_a_text_layer_is_not_touched(engine: Loader) -> None:
    page = _Page(200)
    for top in _TOPS:
        page.line(top, (120, 220), (280, 340))
    table = _grid(engine, page)

    assert _read(engine, page, table, ocr_block=False) is table
    assert _borders(table) == [200]


def test_a_table_without_a_detected_line_stays(engine: Loader) -> None:
    page = _Page(200)
    table = _grid(engine, page)

    assert _read(engine, page, table) is table
