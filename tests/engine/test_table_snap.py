"""A table with a text layer builds its grid again with the text of the layer.

The boundaries move off the lines and the words of the layer, so that no
boundary cuts a value between two cells. A body row that holds two rows of
the layer splits, unless the lower lines wrap the values above. A line of
text joins the cells of one row that it crosses, and a run of numbers keeps
them. A table without a layer keeps the grid of the model.
"""

from __future__ import annotations

from typing import Any

from PIL import Image

from ._helpers import Loader

_SIZE = (300, 200)


def _chars(text: str, x: float, y0: float, y1: float) -> list[dict[str, Any]]:
    return [
        {"char": char, "bbox": [x + 5 * i, y0, x + 5 * i + 5, y1]}
        for i, char in enumerate(text)
    ]


def _model_grid(engine: Loader) -> Any:
    schema = engine("surya.table_rec.schema")
    grid = engine("surya.table_rec.grid")
    boxes = [
        ("table row", [10.0, 20.0, 290.0, 60.0]),
        ("table row", [10.0, 70.0, 290.0, 110.0]),
        ("table column", [20.0, 10.0, 140.0, 190.0]),
        ("table column", [150.0, 10.0, 280.0, 190.0]),
    ]
    detections = [
        schema.TableDetection(label=label, score=0.9, bbox=bbox)
        for label, bbox in boxes
    ]
    return grid.build_grid(detections, _SIZE)


def test_a_table_with_a_layer_moves_its_boundaries_off_the_text(
    engine: Loader,
) -> None:
    processor = engine("marker.processors.table").TableProcessor
    # The second word, at x = 130 to 150, crosses the middle between the
    # columns at x = 145, and the line crosses the middle between the rows.
    chars = _chars("12 3456", 115, 58, 80)
    line = {"text": "12 3456", "bbox": [115, 58, 150, 80], "chars": chars}
    tables = [_model_grid(engine), _model_grid(engine)]
    ocr_table = tables[1]
    image = Image.new("RGB", _SIZE, "white")
    table_data = [
        {"ocr_block": False, "table_text_lines": [line], "table_image": image},
        {"ocr_block": True, "table_image": image},
    ]

    processor.snap_to_text_layer(object.__new__(processor), tables, table_data)

    assert [r.bbox[1::2] for r in tables[0].rows] == [[0, 58], [58, 200]]
    assert [c.bbox[0::2] for c in tables[0].cols] == [[0, 150], [150, 300]]
    assert tables[0].detections == ocr_table.detections
    assert tables[1] is ocr_table


def test_the_words_of_a_line_come_from_its_characters(engine: Loader) -> None:
    processor = engine("marker.processors.table").TableProcessor
    line = {"text": "ab cd", "bbox": [0, 0, 25, 10], "chars": _chars("ab cd", 0, 0, 10)}

    assert processor.word_boxes(line) == [[0, 0, 10, 10], [15, 0, 25, 10]]


def test_a_line_without_characters_is_one_word(engine: Loader) -> None:
    processor = engine("marker.processors.table").TableProcessor
    line = {"text": "ab cd", "bbox": [0, 0, 25, 10]}

    assert processor.word_boxes(line) == [[0, 0, 25, 10]]


def _snapped_lines(engine: Loader, *texts: str) -> Any:
    processor = engine("marker.processors.table").TableProcessor
    lines = [
        {
            "text": text,
            "bbox": [100, 30, 100 + 5 * len(text), 50],
            "chars": _chars(text, 100, 30, 50),
        }
        for text in texts
    ]
    tables = [_model_grid(engine)]
    image = Image.new("RGB", _SIZE, "white")
    table_data = [{"ocr_block": False, "table_text_lines": lines, "table_image": image}]

    processor.snap_to_text_layer(object.__new__(processor), tables, table_data)

    return [(c.row_id, c.col_id, c.colspan) for c in tables[0].cells]


def test_a_line_of_text_joins_the_cells_that_it_crosses(engine: Loader) -> None:
    # The words run from x = 100 to 185, on both sides of the column boundary
    # at 145.
    assert _snapped_lines(engine, "Mean load at rest")[:2] == [(0, 0, 2), (1, 0, 1)]


def test_a_run_of_numbers_keeps_its_cells(engine: Loader) -> None:
    cells = _snapped_lines(engine, "12.5 30.0 41.25 7")

    assert cells == [(0, 0, 1), (0, 1, 1), (1, 0, 1), (1, 1, 1)]


def _layer_rows(
    engine: Loader, rows: list[tuple[float, list[tuple[str, float]]]]
) -> Any:
    # Each row of the layer is its top and its (text, x) pieces, 15 px high.
    processor = engine("marker.processors.table").TableProcessor
    lines = []
    for top, pieces in rows:
        for text, x in pieces:
            lines.append(
                {
                    "text": text,
                    "bbox": [x, top, x + 5 * len(text), top + 15],
                    "chars": _chars(text, x, top, top + 15),
                }
            )
    tables = [_model_grid(engine)]
    image = Image.new("RGB", _SIZE, "white")
    table_data = [{"ocr_block": False, "table_text_lines": lines, "table_image": image}]

    processor.snap_to_text_layer(object.__new__(processor), tables, table_data)

    return [r.bbox[1::2] for r in tables[0].rows]


def test_a_body_row_of_two_layer_rows_splits(engine: Loader) -> None:
    rows = _layer_rows(
        engine,
        [(120, [("Alpha", 30), ("Beta", 160)]), (160, [("Gamma", 30), ("Delta", 160)])],
    )

    assert rows == [[0, 65], [65, 147.5], [147.5, 200]]


def test_the_wrapped_values_of_a_body_row_keep_it(engine: Loader) -> None:
    rows = _layer_rows(
        engine,
        [
            (120, [("Total mass of the", 30), ("Mean load of the", 160)]),
            (137, [("assembly", 30), ("frame", 160)]),
        ],
    )

    assert rows == [[0, 65], [65, 200]]
