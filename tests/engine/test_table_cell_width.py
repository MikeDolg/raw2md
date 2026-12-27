"""The width of a table cell on an OCR page, fitted to the detected lines.

The table model can put a column border through a value. Each half of the
value then reads as a number of its own, so the crop of one cell must show
the whole value and the crop of the other cell nothing of it.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from ._helpers import Loader

# Three columns of 100 px in one row of 40 px.
_LEFT = [0.0, 40.0, 100.0, 80.0]
_MIDDLE = [100.0, 40.0, 200.0, 80.0]
_RIGHT = [200.0, 40.0, 300.0, 80.0]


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
                row_id=0,
                colspan=1,
                within_row_id=index,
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


def _widths(cells: list[Any]) -> list[list[float]]:
    return [cell.bbox[::2] for cell in cells]


def test_a_number_on_a_border_goes_to_the_cell_with_its_larger_part(
    engine: Loader,
) -> None:
    number = [80.0, 50.0, 150.0, 70.0]

    cells = _aligned(engine, [_LEFT, _MIDDLE, _RIGHT], [number])

    assert _widths(cells) == [[0, 80], [80, 200], [200, 300]]


def test_a_number_goes_to_the_cell_before_the_border(engine: Loader) -> None:
    number = [50.0, 50.0, 120.0, 70.0]

    cells = _aligned(engine, [_LEFT, _MIDDLE], [number])

    assert _widths(cells) == [[0, 120], [120, 200]]


def test_a_line_wider_than_its_cell_moves_no_border(engine: Loader) -> None:
    heading = [40.0, 50.0, 210.0, 70.0]

    cells = _aligned(engine, [_LEFT, _MIDDLE, _RIGHT], [heading])

    assert _widths(cells) == [[0, 100], [100, 200], [200, 300]]


def test_a_line_without_half_of_its_width_in_a_cell_moves_no_border(
    engine: Loader,
) -> None:
    narrow = [100.0, 40.0, 130.0, 80.0]
    after = [130.0, 40.0, 230.0, 80.0]
    line = [60.0, 50.0, 160.0, 70.0]

    cells = _aligned(engine, [_LEFT, narrow, after], [line])

    assert _widths(cells) == [[0, 100], [100, 130], [130, 230]]


def test_a_number_cut_in_half_goes_to_one_cell(engine: Loader) -> None:
    number = [70.0, 50.0, 130.0, 70.0]

    cells = _aligned(engine, [_LEFT, _MIDDLE], [number])

    assert _widths(cells) == [[0, 130], [130, 200]]


def test_a_value_inside_a_merged_cell_moves_no_border(engine: Loader) -> None:
    merged = [0.0, 0.0, 200.0, 40.0]
    # The value stands over the border of the columns below.
    title = [60.0, 10.0, 140.0, 30.0]
    values = [[10.0, 50.0, 90.0, 70.0], [110.0, 50.0, 190.0, 70.0]]

    cells = _aligned(engine, [merged, _LEFT, _MIDDLE], [title, *values])

    assert _widths(cells) == [[0, 200], [0, 100], [100, 200]]


def test_a_merged_cell_takes_a_value_over_its_edge(engine: Loader) -> None:
    merged = [0.0, 40.0, 200.0, 80.0]
    value = [60.0, 50.0, 215.0, 70.0]

    cells = _aligned(engine, [merged, _RIGHT], [value])

    assert _widths(cells) == [[0, 215], [215, 300]]


def test_a_cell_keeps_its_own_line_whole(engine: Loader) -> None:
    # The model joined two rows, and only the value of one crosses the border.
    tall_left, tall_right = [0.0, 0.0, 100.0, 80.0], [100.0, 0.0, 200.0, 80.0]
    across = [40.0, 10.0, 120.0, 30.0]
    own = [110.0, 50.0, 190.0, 70.0]

    cells = _aligned(engine, [tall_left, tall_right], [across, own])

    assert _widths(cells) == [[0, 120], [110, 200]]


def test_a_cell_covered_by_the_value_of_its_neighbour_is_not_read(
    engine: Loader,
) -> None:
    narrow = [100.0, 40.0, 110.0, 80.0]
    value = [20.0, 50.0, 115.0, 70.0]

    wide, covered = _aligned(engine, [_LEFT, narrow], [value])

    assert wide.bbox[::2] == [0, 115]
    assert covered.text_lines == []
    assert covered.bbox == narrow


def test_a_value_whose_height_went_to_another_cell_moves_no_border(
    engine: Loader,
) -> None:
    short = [0.0, 0.0, 100.0, 40.0]
    # The merged cell holds less of the width and more of the area.
    merged = [100.0, 0.0, 200.0, 80.0]
    value = [70.0, 25.0, 120.0, 53.0]

    cells = _aligned(engine, [short, merged], [value])

    assert _widths(cells) == [[0, 100], [100, 200]]


def test_the_width_fit_keeps_the_fitted_height(engine: Loader) -> None:
    number = [80.0, 34.0, 150.0, 70.0]

    _, middle = _aligned(engine, [_LEFT, _MIDDLE], [number])

    assert middle.bbox == [80, 34, 200, 80]
