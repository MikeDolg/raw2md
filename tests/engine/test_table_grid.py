"""The grid of a table comes from the boxes of rows, columns, and spans.

Of two rows or columns that overlap by half or more, the box of the higher
score stays. Neighbors meet in the middle of their gap or overlap, and the
outer boxes reach the edges of the crop. A spanning cell joins the rectangle
of the cells whose centers it holds, and a header box marks each row that it
covers by more than half of the row height. With the text of the crop, a
boundary moves off the lines and the words to the nearest free point between
the centers of its two neighbors, and a row that holds no line and is lower
than a share of a line folds into its neighbors. A body row that holds two rows of
the text splits between them unless the lower lines wrap, and a line of one
value joins the cells of one row that its words fall in.
"""

from __future__ import annotations

from typing import Any

from ._helpers import Loader

_SIZE = (300, 200)


def _box(label: str, bbox: list[float], score: float = 0.9) -> dict[str, Any]:
    return {"label": label, "score": score, "bbox": bbox}


def _row(y0: float, y1: float, score: float = 0.9) -> dict[str, Any]:
    return _box("table row", [10.0, y0, 290.0, y1], score)


def _col(x0: float, x1: float, score: float = 0.9) -> dict[str, Any]:
    return _box("table column", [x0, 10.0, x1, 190.0], score)


def _grid(engine: Loader, boxes: list[dict[str, Any]]) -> Any:
    schema = engine("surya.table_rec.schema")
    grid = engine("surya.table_rec.grid")
    return grid.build_grid([schema.TableDetection(**b) for b in boxes], _SIZE)


def _cells(result: Any) -> list[tuple[int, int, int, int]]:
    return [(c.row_id, c.col_id, c.rowspan, c.colspan) for c in result.cells]


def _three_by_two() -> list[dict[str, Any]]:
    return [
        _row(20, 60),
        _row(70, 110),
        _row(120, 180),
        _col(20, 140),
        _col(150, 280),
    ]


def test_cells_are_the_crossings_of_rows_and_columns(engine: Loader) -> None:
    result = _grid(engine, _three_by_two())

    assert _cells(result) == [(r, c, 1, 1) for r in range(3) for c in range(2)]
    assert [c.cell_id for c in result.cells] == list(range(6))
    assert [c.within_row_id for c in result.cells] == [0, 1] * 3
    assert result.cells[3].bbox == [145.0, 65.0, 300.0, 115.0]
    assert result.image_bbox == [0.0, 0.0, 300.0, 200.0]


def test_neighbors_meet_in_the_middle_and_reach_the_crop(engine: Loader) -> None:
    result = _grid(engine, _three_by_two())

    assert [r.bbox[1::2] for r in result.rows] == [[0, 65], [65, 115], [115, 200]]
    assert [c.bbox[0::2] for c in result.cols] == [[0, 145], [145, 300]]


def test_overlapping_neighbors_meet_in_the_overlap(engine: Loader) -> None:
    grid = engine("surya.table_rec.grid")

    tiled = grid.tile([[0, 20, 9, 70], [0, 60, 9, 100]], grid.ROWS, 120)

    assert [b[1::2] for b in tiled] == [[0, 65], [65, 120]]


def test_a_boundary_stays_between_the_centers(engine: Loader) -> None:
    grid = engine("surya.table_rec.grid")

    tiled = grid.tile([[0, 20, 9, 30], [0, 0, 9, 100]], grid.ROWS, 120)

    assert [b[1::2] for b in tiled] == [[0, 25], [25, 120]]


def test_an_overlapping_row_of_a_lower_score_goes(engine: Loader) -> None:
    boxes = [*_three_by_two(), _row(25, 70, score=0.8)]

    result = _grid(engine, boxes)

    assert len(result.rows) == 3


def test_a_row_that_overlaps_less_stays(engine: Loader) -> None:
    boxes = [*_three_by_two(), _row(50, 75, score=0.8)]

    result = _grid(engine, boxes)

    assert len(result.rows) == 4


def test_a_box_at_the_score_threshold_counts_for_nothing(engine: Loader) -> None:
    boxes = [*_three_by_two(), _col(285, 299, score=0.5)]

    result = _grid(engine, boxes)

    assert len(result.cols) == 2


def test_a_spanning_cell_joins_the_cells_of_its_centers(engine: Loader) -> None:
    boxes = [*_three_by_two(), _box("table spanning cell", [20, 25, 280, 55])]

    result = _grid(engine, boxes)

    assert _cells(result)[:3] == [(0, 0, 1, 2), (1, 0, 1, 1), (1, 1, 1, 1)]
    assert result.cells[0].bbox == [0.0, 0.0, 300.0, 65.0]
    assert [c.within_row_id for c in result.cells[:3]] == [0, 0, 1]
    assert len(result.unmerged_cells) == 6


def test_a_spanning_cell_joins_rows_and_columns(engine: Loader) -> None:
    boxes = [
        *_three_by_two(),
        _box("table spanning cell", [70, 30, 225, 95]),
    ]

    result = _grid(engine, boxes)

    assert _cells(result)[0] == (0, 0, 2, 2)
    assert [c.row_id for c in result.cells[1:]] == [2, 2]


def test_a_spanning_cell_over_a_joined_cell_joins_nothing(engine: Loader) -> None:
    boxes = [
        *_three_by_two(),
        _box("table spanning cell", [20, 25, 280, 55]),
        _box("table spanning cell", [20, 25, 140, 105], score=0.7),
    ]

    result = _grid(engine, boxes)

    assert _cells(result)[:2] == [(0, 0, 1, 2), (1, 0, 1, 1)]


def test_a_spanning_cell_of_one_center_joins_nothing(engine: Loader) -> None:
    boxes = [*_three_by_two(), _box("table spanning cell", [20, 25, 140, 55])]

    result = _grid(engine, boxes)

    assert _cells(result) == [(r, c, 1, 1) for r in range(3) for c in range(2)]


def test_a_header_box_marks_the_rows_that_it_covers_by_half(engine: Loader) -> None:
    header = _box("table column header", [10, 15, 290, 95])

    result = _grid(engine, [*_three_by_two(), header])

    assert [r.is_header for r in result.rows] == [True, True, False]
    assert [c.is_header for c in result.cells] == [True] * 4 + [False] * 2


def test_a_header_box_over_less_than_half_of_a_row_leaves_it(engine: Loader) -> None:
    header = _box("table column header", [10, 15, 290, 85])

    result = _grid(engine, [*_three_by_two(), header])

    assert [r.is_header for r in result.rows] == [True, False, False]


def test_the_first_row_is_a_header_without_the_model_flag(engine: Loader) -> None:
    result = _grid(engine, _three_by_two())

    assert not any(r.is_header for r in result.rows)
    assert [c.is_header for c in result.cells] == [True] * 2 + [False] * 4


def _snapped(
    engine: Loader, line_boxes: list[list[float]], word_boxes: list[list[float]]
) -> Any:
    schema = engine("surya.table_rec.schema")
    grid = engine("surya.table_rec.grid")
    return grid.build_grid(
        [schema.TableDetection(**b) for b in _three_by_two()],
        _SIZE,
        line_boxes=line_boxes,
        word_boxes=word_boxes,
    )


def test_a_row_boundary_moves_to_the_nearest_end_of_a_line(engine: Loader) -> None:
    result = _snapped(engine, [[20, 58, 120, 80]], [])

    assert [r.bbox[1::2] for r in result.rows] == [[0, 58], [58, 115], [115, 200]]
    assert [c.bbox[0::2] for c in result.cols] == [[0, 145], [145, 300]]


def test_a_column_boundary_moves_past_words_that_touch(engine: Loader) -> None:
    result = _snapped(engine, [], [[100, 20, 138, 40], [136, 20, 170, 40]])

    assert [c.bbox[0::2] for c in result.cols] == [[0, 170], [170, 300]]


def test_a_boundary_without_a_free_point_stays_in_the_middle(engine: Loader) -> None:
    lines: list[list[float]] = [
        [20, 30, 120, 170],
        [150, 5, 200, 25],
        [150, 180, 200, 195],
    ]

    result = _snapped(engine, lines, [])

    assert [r.bbox[1::2] for r in result.rows][:2] == [[0, 65], [65, 115]]


def test_of_two_free_points_at_one_distance_the_lower_wins(engine: Loader) -> None:
    grid = engine("surya.table_rec.grid")

    assert grid.free_point(65, 40, 90, [(55, 75)]) == 55
    assert grid.free_point(65, 40, 90, [(20, 30)]) == 65


def _four_rows() -> list[dict[str, Any]]:
    return [
        _row(20, 50),
        _row(52, 58),
        _row(64, 100),
        _row(110, 180),
        _col(20, 140),
        _col(150, 280),
    ]


def _three_lines() -> list[list[float]]:
    return [[30, 28, 120, 50], [30, 64, 120, 86], [30, 118, 120, 140]]


def test_a_sliver_row_between_two_lines_folds(engine: Loader) -> None:
    result = _grid_of(engine, _four_rows(), _three_lines())

    assert [r.bbox[1::2] for r in result.rows] == [[0, 56], [56, 105], [105, 200]]
    assert _cells(result) == [(r, c, 1, 1) for r in range(3) for c in range(2)]


def test_a_blank_row_of_a_line_height_stays(engine: Loader) -> None:
    lines: list[list[float]] = [[30, 30, 120, 50], [30, 120, 120, 140]]
    boxes = [_row(20, 50), _row(55, 75), _row(80, 100), _row(110, 180)]

    result = _grid_of(engine, [*boxes, _col(20, 140)], lines)

    assert len(result.rows) == 4


def test_a_thin_row_that_holds_a_line_stays(engine: Loader) -> None:
    lines = [*_three_lines(), [200.0, 56.0, 230.0, 59.0]]

    result = _grid_of(engine, _four_rows(), lines)

    assert len(result.rows) == 4


def test_a_strip_over_the_edge_of_a_line_folds_off_the_line(engine: Loader) -> None:
    grid = engine("surya.table_rec.grid")
    rows = [[0, 0, 9, 40], [0, 40, 9, 50], [0, 50, 9, 100]]

    folded = grid.fold_slivers(rows, [[0, 10, 9, 46], [0, 60, 9, 80]])

    assert [b[1::2] for b in folded] == [[0, 46], [46, 100]]


def test_a_sliver_at_the_edge_of_the_crop_folds_into_the_next_row(
    engine: Loader,
) -> None:
    grid = engine("surya.table_rec.grid")
    rows = [[0, 0, 9, 4], [0, 4, 9, 50], [0, 50, 9, 96], [0, 96, 9, 100]]

    folded = grid.fold_slivers(rows, [[0, 10, 9, 30], [0, 60, 9, 80]])

    assert [b[1::2] for b in folded] == [[0, 50], [50, 100]]


def test_without_lines_or_with_slivers_only_the_rows_stay(engine: Loader) -> None:
    grid = engine("surya.table_rec.grid")
    rows = [[0, 0, 9, 4], [0, 4, 9, 8]]

    assert grid.fold_slivers(rows, []) == rows
    assert grid.fold_slivers(rows, [[0, 20, 9, 40]]) == rows


def _grid_of(
    engine: Loader, boxes: list[dict[str, Any]], line_boxes: list[list[float]]
) -> Any:
    schema = engine("surya.table_rec.schema")
    grid = engine("surya.table_rec.grid")
    return grid.build_grid(
        [schema.TableDetection(**b) for b in boxes], _SIZE, line_boxes=line_boxes
    )


def test_a_crop_without_boxes_is_one_cell(engine: Loader) -> None:
    result = _grid(engine, [_col(20, 140), _col(150, 280)])

    assert _cells(result) == [(0, 0, 1, 1), (0, 1, 1, 1)]
    assert result.rows[0].bbox == [0.0, 0.0, 300.0, 200.0]
    assert _cells(_grid(engine, [])) == [(0, 0, 1, 1)]


def _joined(engine: Loader, boxes: list[dict[str, Any]], *lines: list[Any]) -> Any:
    schema = engine("surya.table_rec.schema")
    grid = engine("surya.table_rec.grid")
    return grid.build_grid(
        [schema.TableDetection(**b) for b in boxes], _SIZE, value_lines=lines
    )


def _three_columns() -> list[dict[str, Any]]:
    return [_row(20, 60), _row(70, 110), _col(20, 90), _col(110, 180), _col(200, 280)]


def test_a_line_of_one_value_joins_the_cells_of_its_words(engine: Loader) -> None:
    words = [[30, 30, 80, 50], [120, 30, 170, 50]]

    result = _joined(engine, _three_columns(), words)

    assert _cells(result)[:2] == [(0, 0, 1, 2), (0, 2, 1, 1)]
    assert result.cells[0].bbox == [0.0, 0.0, 190.0, 65.0]
    assert [c.within_row_id for c in result.cells[:2]] == [0, 1]
    assert [c.cell_id for c in result.cells] == list(range(5))


def test_a_joined_cell_covers_the_columns_between_its_words(engine: Loader) -> None:
    result = _joined(engine, _three_columns(), [[30, 75, 80, 95], [210, 75, 270, 95]])

    assert _cells(result)[3:] == [(1, 0, 1, 3)]


def test_lines_that_share_a_cell_join_one_cell(engine: Loader) -> None:
    first = [[30, 30, 80, 50], [120, 30, 170, 50]]
    second = [[120, 30, 170, 50], [210, 30, 270, 50]]

    result = _joined(engine, _three_columns(), first, second)

    assert _cells(result)[0] == (0, 0, 1, 3)


def test_a_line_in_one_cell_joins_nothing(engine: Loader) -> None:
    result = _joined(engine, _three_columns(), [[30, 30, 50, 50], [60, 30, 80, 50]])

    assert _cells(result) == [(r, c, 1, 1) for r in range(2) for c in range(3)]


def test_a_line_across_two_rows_joins_nothing(engine: Loader) -> None:
    result = _joined(engine, _three_columns(), [[30, 30, 80, 50], [120, 80, 170, 100]])

    assert _cells(result) == [(r, c, 1, 1) for r in range(2) for c in range(3)]


def test_a_line_over_a_cell_of_two_rows_joins_nothing(engine: Loader) -> None:
    span = _box("table spanning cell", [120, 25, 170, 140])

    result = _joined(
        engine, [*_three_columns(), span], [[30, 30, 80, 50], [210, 30, 270, 50]]
    )

    assert _cells(result)[:3] == [(0, 0, 1, 1), (0, 1, 2, 1), (0, 2, 1, 1)]


def test_a_line_joins_a_spanning_cell_of_its_row(engine: Loader) -> None:
    span = _box("table spanning cell", [20, 25, 180, 55])

    result = _joined(
        engine, [*_three_columns(), span], [[120, 30, 170, 50], [210, 30, 270, 50]]
    )

    assert _cells(result)[0] == (0, 0, 1, 3)


def _line(text: str, x0: float, y0: float, x1: float, y1: float) -> dict[str, Any]:
    return {"text": text, "bbox": [x0, y0, x1, y1]}


def _two_text_rows() -> list[dict[str, Any]]:
    return [
        _line("Alpha", 30, 80, 80, 95),
        _line("Beta", 160, 80, 200, 95),
        _line("Gamma", 30, 120, 80, 135),
        _line("Delta", 160, 120, 210, 135),
    ]


def _split(
    engine: Loader,
    boxes: list[dict[str, Any]],
    lines: list[dict[str, Any]],
    wraps: Any = lambda line, next_line, width: False,
) -> Any:
    schema = engine("surya.table_rec.schema")
    grid = engine("surya.table_rec.grid")
    return grid.build_grid(
        [schema.TableDetection(**b) for b in boxes],
        _SIZE,
        text_lines=lines,
        wraps=wraps,
    )


def _tall_row(*extra: dict[str, Any]) -> list[dict[str, Any]]:
    header = _box("table column header", [10, 15, 290, 60])
    return [_row(20, 60), _row(70, 150), _col(20, 140), _col(150, 280), header, *extra]


def test_a_body_row_splits_between_two_rows_of_text(engine: Loader) -> None:
    result = _split(engine, _tall_row(), _two_text_rows())

    assert [r.bbox[1::2] for r in result.rows] == [[0, 65], [65, 107.5], [107.5, 200]]
    assert _cells(result) == [(r, c, 1, 1) for r in range(3) for c in range(2)]
    assert [r.is_header for r in result.rows] == [True, False, False]


def test_a_row_stays_whole_when_the_lower_lines_wrap(engine: Loader) -> None:
    def wraps(line: dict[str, Any], next_line: dict[str, Any], width: float) -> bool:
        return True

    result = _split(engine, _tall_row(), _two_text_rows(), wraps)

    assert len(result.rows) == 2


def test_one_column_without_a_wrap_splits_the_row(engine: Loader) -> None:
    def wraps(line: dict[str, Any], next_line: dict[str, Any], width: float) -> bool:
        return bool(line["text"] == "Alpha")

    result = _split(engine, _tall_row(), _two_text_rows(), wraps)

    assert len(result.rows) == 3


def test_the_wrap_test_gets_the_text_width_of_the_column(engine: Loader) -> None:
    calls = []

    def wraps(line: dict[str, Any], next_line: dict[str, Any], width: float) -> bool:
        calls.append((line["text"], next_line["text"], width))
        return True

    _split(engine, _tall_row(), _two_text_rows(), wraps)

    assert sorted(calls) == [("Alpha", "Gamma", 50), ("Beta", "Delta", 50)]


def test_a_header_row_stays_whole(engine: Loader) -> None:
    boxes = _tall_row(_box("table column header", [10, 15, 290, 150]))

    result = _split(engine, boxes, _two_text_rows())

    assert len(result.rows) == 2


def test_a_row_under_a_cell_of_two_rows_stays_whole(engine: Loader) -> None:
    boxes = _tall_row(_box("table spanning cell", [20, 25, 140, 140]))

    result = _split(engine, boxes, _two_text_rows())

    assert len(result.rows) == 2


def test_a_row_of_text_in_one_column_splits_nothing(engine: Loader) -> None:
    lines = [*_two_text_rows()[:2], _line("Gamma", 30, 120, 80, 135)]

    result = _split(engine, _tall_row(), lines)

    assert len(result.rows) == 2


def test_fragments_of_one_cell_do_not_split_the_row(engine: Loader) -> None:
    lines = [
        _line("One", 30, 80, 60, 95),
        _line("Two", 90, 80, 120, 95),
        _line("Three", 30, 120, 60, 135),
        _line("Four", 90, 120, 120, 135),
    ]

    result = _split(engine, _tall_row(), lines)

    assert len(result.rows) == 2


def test_a_cut_through_a_line_between_the_groups_stays_out(engine: Loader) -> None:
    lines = [*_two_text_rows(), _line("Note", 160, 98, 200, 118)]

    result = _split(engine, _tall_row(), lines)

    assert len(result.rows) == 2


def test_a_spanning_cell_of_the_row_repeats_in_each_part(engine: Loader) -> None:
    boxes = [
        *_tall_row(_box("table spanning cell", [20, 75, 215, 145])),
        _col(255, 295),
    ]
    lines = [
        *_two_text_rows(),
        _line("Eta", 258, 80, 292, 95),
        _line("Zeta", 258, 120, 292, 135),
    ]

    result = _split(engine, boxes, lines)

    assert _cells(result)[3:] == [
        (1, 0, 1, 2),
        (1, 2, 1, 1),
        (2, 0, 1, 2),
        (2, 2, 1, 1),
    ]


def test_a_fold_does_not_join_rows_for_a_span_over_the_moved_centers(
    engine: Loader,
) -> None:
    span = _box("table spanning cell", [10.0, 27.0, 290.0, 82.0], 0.9)

    result = _grid_of(engine, [*_four_rows(), span], _three_lines())

    assert len(result.rows) == 3
    assert all(cell.rowspan == 1 for cell in result.cells)


def test_a_sliver_folds_onto_its_edge_that_cuts_no_line(engine: Loader) -> None:
    grid = engine("surya.table_rec.grid")
    rows = [[0, 0, 9, 40], [0, 40, 9, 50], [0, 50, 9, 100]]

    folded = grid.fold_slivers(rows, [[0, 10, 9, 30], [0, 40, 9, 70]])

    assert [b[1::2] for b in folded] == [[0, 40], [40, 100]]


def _pair_columns() -> list[dict[str, Any]]:
    return [_col(10, 70), _col(80, 140), _col(150, 210), _col(220, 290)]


def _worded(
    engine: Loader, boxes: list[dict[str, Any]], words: list[list[float]]
) -> Any:
    schema = engine("surya.table_rec.schema")
    grid = engine("surya.table_rec.grid")
    return grid.build_grid(
        [schema.TableDetection(**b) for b in boxes],
        _SIZE,
        line_boxes=words,
        word_boxes=words,
    )


def _shifted_pairs() -> tuple[list[dict[str, Any]], list[list[float]]]:
    """Two pairs of columns; the lines of the right one stand 7 px lower."""
    boxes = [_row(y, y + 10) for y in (20, 31, 50, 61, 80, 91)]
    words: list[list[float]] = []
    for y in (20, 50, 80):
        words += [[15, y, 60, y + 12], [85, y, 130, y + 12]]
        words += [[155, y + 7, 200, y + 19], [225, y + 7, 280, y + 19]]
    return [*boxes, *_pair_columns()], words


def test_two_pairs_with_shifted_lines_share_their_rows(engine: Loader) -> None:
    boxes, words = _shifted_pairs()

    result = _worded(engine, boxes, words)

    assert _cells(result) == [(r, c, 1, 1) for r in range(3) for c in range(4)]
    for top, row in zip((20, 50, 80), result.rows, strict=True):
        assert row.bbox[1] <= top
        assert row.bbox[3] >= top + 19


def test_rows_with_blank_cells_of_one_pair_stay(engine: Loader) -> None:
    # The left pair ends a row before the right pair starts: no shared height.
    boxes = [_row(20, 40), _row(50, 70), _row(80, 100), *_pair_columns()]
    words: list[list[float]] = [
        [15, 24, 60, 36],
        [85, 24, 130, 36],
        [155, 54, 200, 66],
        [225, 54, 280, 66],
        [15, 84, 60, 96],
        [85, 84, 130, 96],
    ]

    result = _worded(engine, boxes, words)

    assert len(result.rows) == 3


def test_rows_with_text_in_one_column_of_both_stay(engine: Loader) -> None:
    boxes, words = _shifted_pairs()

    result = _worded(engine, boxes, [*words, [85, 34, 130, 46]])

    assert len(result.rows) == 4


def test_a_header_row_does_not_join_a_body_row(engine: Loader) -> None:
    boxes, words = _shifted_pairs()
    header = _box("table column header", [10, 5, 290, 29])

    result = _worded(engine, [*boxes, header], words)

    assert [r.is_header for r in result.rows] == [True, False, False, False]


def test_a_cell_of_two_rows_shrinks_with_the_joined_rows(engine: Loader) -> None:
    boxes, words = _shifted_pairs()
    boxes = [*boxes, _col(292, 299), _box("table spanning cell", [291, 48, 300, 72])]

    result = _worded(engine, boxes, words)

    assert len(result.rows) == 3
    assert all((c.rowspan, c.colspan) == (1, 1) for c in result.cells)


def test_a_cell_that_holds_one_of_the_rows_keeps_them(engine: Loader) -> None:
    boxes, words = _shifted_pairs()
    boxes = [*boxes, _col(292, 299), _box("table spanning cell", [291, 60, 300, 90])]

    result = _worded(engine, boxes, words)

    assert (2, 4, 2, 1) in _cells(result)
    assert len(result.rows) == 5


def test_an_empty_spanning_cell_does_not_take_the_values_beside_it(
    engine: Loader,
) -> None:
    boxes, words = _shifted_pairs()
    empty = _box("table spanning cell", [150, 0, 290, 31])

    result = _worded(engine, [*boxes, empty], words)

    assert (0, 2, 1, 2) in _cells(result)
    assert len(result.rows) == 4


def test_a_short_word_elsewhere_does_not_lower_the_overlap(engine: Loader) -> None:
    boxes = [_row(20, 30), _row(31, 40), *_pair_columns()]
    words: list[list[float]] = [[15, 20, 60, 30], [155, 29.5, 200, 39.5]]

    apart = _worded(engine, boxes, words)
    short = _worded(engine, boxes, [*words, [85, 21, 130, 22]])

    assert len(apart.rows) == len(short.rows) == 2
