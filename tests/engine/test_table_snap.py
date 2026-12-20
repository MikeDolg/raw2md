"""A table with a text layer builds its grid again with the text of the layer.

The boundaries move off the lines and the words of the layer, so that no
boundary cuts a value between two cells. A table without a layer keeps the
grid of the model.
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
