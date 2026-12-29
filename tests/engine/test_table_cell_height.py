"""The height of a table cell on an OCR page, fitted to the detected lines.

The crop of a cell must show the whole value of the cell and nothing of the
rows above and below. A line whose middle lies in the cell belongs to its row
and never cuts the cell. A cell that only the edges of other rows touch has
no value, so the recognition model does not read it.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from PIL import Image

from ._helpers import Loader

# Two columns of 100 px and rows of 40 px.
_LEFT = [0.0, 40.0, 100.0, 80.0]
_RIGHT = [100.0, 40.0, 200.0, 80.0]
_LEFT_BELOW = [0.0, 80.0, 100.0, 120.0]


def _rectangle(box: list[float]) -> list[list[float]]:
    x0, y0, x1, y1 = box
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


def _aligned(
    engine: Loader, cells: list[list[float]], lines: list[list[float]]
) -> list[Any]:
    schema = engine("surya.table_rec.schema")
    polygon_box = engine("surya.common.polygon").PolygonBox
    table = SimpleNamespace(
        cells=[
            schema.TableCell(
                polygon=_rectangle(box),
                row_id=index,
                colspan=1,
                within_row_id=0,
                cell_id=index,
                is_header=False,
            )
            for index, box in enumerate(cells)
        ]
    )
    processor = engine("marker.processors.table").TableProcessor
    processor.align_table_cells(
        object.__new__(processor),
        table,
        SimpleNamespace(
            bboxes=[polygon_box(polygon=_rectangle(line)) for line in lines]
        ),
    )
    aligned: list[Any] = table.cells
    return aligned


def _heights(cells: list[Any]) -> list[list[float]]:
    return [cell.bbox[1::2] for cell in cells]


def test_a_line_of_the_same_row_does_not_cut_the_next_cell(engine: Loader) -> None:
    wide_label = [5.0, 48.0, 120.0, 64.0]
    value = [140.0, 50.0, 180.0, 66.0]

    cells = _aligned(engine, [_LEFT, _RIGHT], [wide_label, value])

    assert _heights(cells) == [[40, 80], [40, 80]]


def test_a_line_of_another_row_cuts_the_cell(engine: Loader) -> None:
    above = [10.0, 20.0, 90.0, 46.0]
    value = [10.0, 52.0, 90.0, 68.0]
    below = [10.0, 74.0, 90.0, 100.0]

    rows = [[0.0, 0.0, 100.0, 40.0], _LEFT, _LEFT_BELOW]
    cells = _aligned(engine, rows, [above, value, below])

    assert _heights(cells) == [[0, 46], [46, 74], [74, 120]]


def test_an_empty_cell_under_a_filled_one_is_not_read(engine: Loader) -> None:
    # The descenders of the value above reach over the row boundary.
    value = [10.0, 55.0, 90.0, 85.0]

    filled, empty = _aligned(engine, [_LEFT, _LEFT_BELOW], [value])

    assert filled.text_lines is None
    assert filled.bbox[1::2] == [40, 85]
    assert empty.text_lines == []


def test_a_cell_without_a_detected_line_is_still_read(engine: Loader) -> None:
    value = [10.0, 50.0, 90.0, 70.0]

    _, far = _aligned(engine, [_LEFT, _RIGHT], [value])

    assert far.text_lines is None
    assert far.bbox == _RIGHT


def test_a_cell_grows_over_its_only_line(engine: Loader) -> None:
    value = [10.0, 34.0, 90.0, 86.0]

    cells = _aligned(engine, [_LEFT], [value])

    assert _heights(cells) == [[34, 86]]


def test_lines_that_leave_no_height_do_not_cut_the_cell(engine: Loader) -> None:
    rows = [[0.0, 0.0, 100.0, 40.0], _LEFT, _LEFT_BELOW]
    above = [10.0, 10.0, 90.0, 64.0]
    value = [10.0, 45.0, 90.0, 75.0]
    below = [10.0, 58.0, 90.0, 118.0]

    cells = _aligned(engine, rows, [above, value, below])

    assert _heights(cells)[1] == [40, 80]


def test_the_parts_of_a_row_on_a_boundary_stay_in_one_cell(engine: Loader) -> None:
    # The boundary at 80 px lies between the middles of the two parts.
    mark = [10.0, 73.0, 22.0, 85.0]
    word = [30.0, 73.0, 90.0, 91.0]

    above, below = _aligned(engine, [_LEFT, _LEFT_BELOW], [mark, word])

    assert above.text_lines == []
    assert below.text_lines is None
    assert below.bbox[1::2] == [73, 120]


def test_an_empty_cell_gets_no_crop(engine: Loader) -> None:
    schema = engine("surya.detection.schema")
    polygon_box = engine("surya.common.polygon").PolygonBox
    value = polygon_box(polygon=_rectangle([10.0, 55.0, 90.0, 85.0]))
    cells = _aligned(engine, [_LEFT, _LEFT_BELOW], [])
    processor_class = engine("marker.processors.table").TableProcessor
    processor = object.__new__(processor_class)
    processor.disable_ocr = False
    processor.detection_model = lambda images: [
        schema.TextDetectionResult(bboxes=[value], image_bbox=[0, 0, 200, 120])
    ]

    _, to_read, _ = processor.needs_ocr(
        [SimpleNamespace(cells=cells, cols=[])],
        [{"ocr_block": True, "table_image": Image.new("RGB", (200, 120))}],
    )

    assert to_read == [[cells[0]]]
