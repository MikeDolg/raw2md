"""The grid of a table from the boxes of a table structure model.

The model gives scored boxes of rows, columns, spanning cells, and the column
header in the pixels of the table crop. `build_grid` keeps the boxes above
`SCORE_THRESHOLD`, drops a row or a column that overlaps a better one, and
tiles each axis: two neighbors meet in the middle of their gap or overlap, and
the outer boxes reach the edges of the crop, so each point of the crop lies in
one cell. With the text of the crop, a boundary that cuts a text line or a
word moves to the nearest point that cuts none. A cell is the intersection of
a row and a column. A spanning cell joins the cells whose centers it holds,
and a line of one value joins the cells of one row that its words fall in. A
row is a header row when a header box covers more than half of its height.
"""

from __future__ import annotations

from collections.abc import Sequence

from raw2md_engine.surya.table_rec.schema import (
    TableCell,
    TableCol,
    TableDetection,
    TableResult,
    TableRow,
)

ROW = "table row"
COLUMN = "table column"
SPANNING_CELL = "table spanning cell"
COLUMN_HEADER = "table column header"

SCORE_THRESHOLD = 0.5
# Of two rows or two columns with this IoU along their axis or more, the box
# of the lower score goes.
SUPPRESS_IOU = 0.5
# A header box marks a row that it covers by more than this share of the row
# height, so a header box of several rows marks each of them.
HEADER_COVER = 0.5

Box = list[float]
Axis = tuple[int, int]
Span = tuple[float, float]

# The indices of the two edges of a box along an axis.
ROWS: Axis = (1, 3)
COLUMNS: Axis = (0, 2)


def suppress(detections: Sequence[TableDetection], axis: Axis) -> list[Box]:
    """The boxes without one that overlaps a box of a higher score.

    The result is in the order of the box centers along `axis`.
    """
    lo, hi = axis
    kept: list[Box] = []
    for detection in sorted(detections, key=lambda d: -d.score):
        box = detection.bbox
        if all(_iou(box[lo], box[hi], k[lo], k[hi]) < SUPPRESS_IOU for k in kept):
            kept.append(list(box))
    return sorted(kept, key=lambda b: b[lo] + b[hi])


def free_point(point: float, lo: float, hi: float, spans: Sequence[Span]) -> float:
    """The point nearest `point` strictly between `lo` and `hi` outside each span.

    A free point is `point` itself or the end of a span; of two at the same
    distance, the lower one wins. When no free point exists, the result is
    `point`.
    """
    near = [(a, b) for a, b in spans if a < hi and b > lo]
    if not any(a < point < b for a, b in near):
        return point
    ends = sorted(
        {v for span in near for v in span if lo < v < hi},
        key=lambda v: (abs(v - point), v),
    )
    for v in ends:
        if not any(a < v < b for a, b in near):
            return v
    return point


def tile(
    boxes: Sequence[Box], axis: Axis, limit: float, spans: Sequence[Span] = ()
) -> list[Box]:
    """Boxes in center order that meet without a gap and reach 0 and `limit`.

    Two neighbors meet in the middle between the end of the first box and the
    start of the second, held between their centers, so each box keeps its
    center. With `spans` of text along the axis, the boundary moves to the
    nearest free point between the two centers.
    """
    lo, hi = axis
    out = [list(b) for b in boxes]
    centers = [(b[lo] + b[hi]) / 2 for b in boxes]
    for k in range(len(out) - 1):
        first, second = out[k], out[k + 1]
        middle = min(max((first[hi] + second[lo]) / 2, centers[k]), centers[k + 1])
        first[hi] = second[lo] = free_point(middle, centers[k], centers[k + 1], spans)
    if out:
        out[0][lo] = 0.0
        out[-1][hi] = float(limit)
    return out


def build_grid(
    detections: Sequence[TableDetection],
    size: tuple[int, int],
    line_boxes: Sequence[Box] = (),
    word_boxes: Sequence[Box] = (),
    value_lines: Sequence[Sequence[Box]] = (),
) -> TableResult:
    """The cells, rows, and columns of a table crop of `size` (width, height).

    A boundary between two rows avoids the height of each of `line_boxes`,
    and a boundary between two columns the width of each of `word_boxes`:
    the boxes of the text in the crop. Each of `value_lines` holds the word
    boxes of a line of one value, which joins the cells of one row that its
    words fall in. A crop without a row or without a column box gets one that
    covers it, so the text of the crop keeps a cell.
    The first row is a header, as the table processor expects;
    `TableRow.is_header` holds the model flag. The result keeps `detections`.
    """
    width, height = float(size[0]), float(size[1])
    by_label: dict[str, list[TableDetection]] = {}
    for detection in detections:
        if detection.score > SCORE_THRESHOLD:
            by_label.setdefault(detection.label, []).append(detection)
    full = [0.0, 0.0, width, height]
    row_spans = [(b[1], b[3]) for b in line_boxes]
    col_spans = [(b[0], b[2]) for b in word_boxes]
    rows = tile(suppress(by_label.get(ROW, []), ROWS), ROWS, height, row_spans)
    cols = tile(suppress(by_label.get(COLUMN, []), COLUMNS), COLUMNS, width, col_spans)
    rows = rows or [full]
    cols = cols or [full]
    headers = _header_rows(rows, by_label.get(COLUMN_HEADER, []))
    spans = _spans(rows, cols, by_label.get(SPANNING_CELL, []))
    for words in value_lines:
        _join_line(rows, cols, spans, words)

    covered = _owners(spans)
    cells: list[TableCell] = []
    for r in range(len(rows)):
        within_row = 0
        for c in range(len(cols)):
            if covered.get((r, c), (r, c)) != (r, c):
                continue
            rowspan, colspan = spans.get((r, c), (1, 1))
            cells.append(
                TableCell(
                    polygon=_cell_box(rows, cols, (r, c), (rowspan, colspan)),
                    row_id=r,
                    col_id=c,
                    rowspan=rowspan,
                    colspan=colspan,
                    within_row_id=within_row,
                    cell_id=len(cells),
                    is_header=r == 0
                    or any(x in headers for x in range(r, r + rowspan)),
                )
            )
            within_row += 1
    unmerged = [
        TableCell(
            polygon=[col[0], row[1], col[2], row[3]],
            row_id=r,
            col_id=c,
            rowspan=1,
            colspan=1,
            within_row_id=c,
            cell_id=r * len(cols) + c,
            is_header=r == 0 or r in headers,
        )
        for r, row in enumerate(rows)
        for c, col in enumerate(cols)
    ]
    return TableResult(
        cells=cells,
        unmerged_cells=unmerged,
        rows=[
            TableRow(
                polygon=[0.0, row[1], width, row[3]], row_id=r, is_header=r in headers
            )
            for r, row in enumerate(rows)
        ],
        cols=[
            TableCol(polygon=[col[0], 0.0, col[2], height], col_id=c, is_header=False)
            for c, col in enumerate(cols)
        ],
        image_bbox=full,
        detections=list(detections),
    )


def _header_rows(rows: Sequence[Box], headers: Sequence[TableDetection]) -> set[int]:
    return {
        r
        for r, row in enumerate(rows)
        if any(
            _overlap(row[1], row[3], h.bbox[1], h.bbox[3])
            > HEADER_COVER * (row[3] - row[1])
            for h in headers
        )
    }


def _spans(
    rows: Sequence[Box], cols: Sequence[Box], detections: Sequence[TableDetection]
) -> dict[tuple[int, int], tuple[int, int]]:
    """The (rowspan, colspan) of each spanning cell by its first row and column.

    A spanning cell covers the cells whose centers it holds, and the boxes go
    by falling score. A box that holds one center or none, or a center of a
    cell that a box of a higher score covers, joins nothing.
    """
    spans: dict[tuple[int, int], tuple[int, int]] = {}
    covered: set[tuple[int, int]] = set()
    for detection in sorted(detections, key=lambda d: -d.score):
        x0, y0, x1, y1 = detection.bbox
        inside = [
            (r, c)
            for r, row in enumerate(rows)
            for c, col in enumerate(cols)
            if x0 <= (col[0] + col[2]) / 2 <= x1 and y0 <= (row[1] + row[3]) / 2 <= y1
        ]
        if len(inside) < 2:
            continue
        r0, r1 = min(r for r, _ in inside), max(r for r, _ in inside)
        c0, c1 = min(c for _, c in inside), max(c for _, c in inside)
        block = {(r, c) for r in range(r0, r1 + 1) for c in range(c0, c1 + 1)}
        if block & covered:
            continue
        covered |= block
        spans[(r0, c0)] = (r1 - r0 + 1, c1 - c0 + 1)
    return spans


def _owners(
    spans: dict[tuple[int, int], tuple[int, int]],
) -> dict[tuple[int, int], tuple[int, int]]:
    """The first row and column of the spanning cell over each covered cell."""
    return {
        (r, c): origin
        for origin, (rowspan, colspan) in spans.items()
        for r in range(origin[0], origin[0] + rowspan)
        for c in range(origin[1], origin[1] + colspan)
    }


def _join_line(
    rows: Sequence[Box],
    cols: Sequence[Box],
    spans: dict[tuple[int, int], tuple[int, int]],
    words: Sequence[Box],
) -> None:
    """Joins in `spans` the cells of one row that the words of a line fall in.

    A word falls in the cell that holds the most of its area. The joined cell
    covers each column between the outer cells. When a cell of that range
    starts in another row or spans another count of rows, nothing joins.
    """
    owners = _owners(spans)
    origins = sorted(
        {owners.get((r, c), (r, c)) for r in range(len(rows)) for c in range(len(cols))}
    )
    boxes = [_cell_box(rows, cols, o, spans.get(o, (1, 1))) for o in origins]
    hit = set()
    for word in words:
        areas = [_area(word, box) for box in boxes]
        best = max(range(len(boxes)), key=areas.__getitem__)
        if areas[best] > 0:
            hit.add(origins[best])
    hit_rows = {r for r, _ in hit}
    if len(hit) < 2 or len(hit_rows) > 1:
        return
    (row,) = hit_rows
    first = min(c for _, c in hit)
    end = max(c + spans.get((r, c), (1, 1))[1] for r, c in hit)
    inside = {owners.get((row, c), (row, c)) for c in range(first, end)}
    rowspan = spans.get((row, first), (1, 1))[0]
    if any(r != row or spans.get((r, c), (1, 1))[0] != rowspan for r, c in inside):
        return
    for origin in inside:
        spans.pop(origin, None)
    spans[(row, first)] = (rowspan, end - first)


def _cell_box(
    rows: Sequence[Box],
    cols: Sequence[Box],
    origin: tuple[int, int],
    span: tuple[int, int],
) -> Box:
    (r, c), (rowspan, colspan) = origin, span
    return [cols[c][0], rows[r][1], cols[c + colspan - 1][2], rows[r + rowspan - 1][3]]


def _area(a: Box, b: Box) -> float:
    return _overlap(a[0], a[2], b[0], b[2]) * _overlap(a[1], a[3], b[1], b[3])


def _overlap(a0: float, a1: float, b0: float, b1: float) -> float:
    return max(0.0, min(a1, b1) - max(a0, b0))


def _iou(a0: float, a1: float, b0: float, b1: float) -> float:
    union = max(a1, b1) - min(a0, b0)
    return _overlap(a0, a1, b0, b1) / union if union > 0 else 0.0
