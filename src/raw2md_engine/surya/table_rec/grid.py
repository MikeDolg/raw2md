"""The grid of a table from the boxes of a table structure model.

The model gives scored boxes of rows, columns, spanning cells, and the column
header in the pixels of the table crop. `build_grid` keeps the boxes above
`SCORE_THRESHOLD`, drops a row or a column that overlaps a better one, and
tiles each axis: two neighbors meet in the middle of their gap or overlap, and
the outer boxes reach the edges of the crop, so each point of the crop lies in
one cell. With the text of the crop, a boundary that cuts a text line or a
word moves to the nearest point that cuts none, and a row that holds no
line and is lower than `SLIVER_HEIGHT` of a line folds into its neighbors.
A cell is the intersection of a row and a column. A spanning cell joins the
cells whose centers it holds. A body row whose cells hold two rows of the
text splits between them, unless in each column with lines of both the lower
line wraps the upper one. Two neighbor rows join when their text stands at
one height in columns side by side. A line of one value then joins the cells
of one row that its words fall in. A row is a header row when a header box
covers more than half of its height.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from itertools import combinations, pairwise
from statistics import median
from typing import Any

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
# Lines that overlap by this share of the lower height or more stand in one
# row of the text.
TEXT_ROW_OVERLAP = 0.5
# Pieces of a text row farther apart than this share of the median line
# height are the values of two columns.
COLUMN_GAP = 0.3
# A row that holds no line of the text and is lower than this share of the
# median line height is a sliver: two boundaries snapped to one gap between
# lines, or a strip over the edges of lines that stand in a neighbor row.
# Measured slivers stay below about 0.65 of a line; a blank row of a table
# keeps the height of a line or more.
SLIVER_HEIGHT = 0.7
# The text of two neighbor rows stands at one height when it overlaps by this
# share of the lower word. Shares from 0 to 0.1 join the same measured rows;
# a gap between the two is the leading of real rows.
BESIDE_OVERLAP = 0.1

Box = list[float]
Axis = tuple[int, int]
Span = tuple[float, float]
Cell = tuple[int, int]
# A text line with its "bbox" and "text".
Line = Mapping[str, Any]
# Whether the second line continues the value of the first in a column of
# the given text width.
Wraps = Callable[[Line, Line, float], bool]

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


def free_point(
    point: float,
    lo: float,
    hi: float,
    spans: Sequence[Span],
    closed: bool = False,
) -> float:
    """The point nearest `point` between `lo` and `hi` outside each span.

    The ends `lo` and `hi` count only when `closed`.

    A free point is `point` itself or the end of a span; of two at the same
    distance, the lower one wins. When no free point exists, the result is
    `point`.
    """
    near = [(a, b) for a, b in spans if a < hi and b > lo]
    if not any(a < point < b for a, b in near):
        return point
    ends = sorted(
        {
            v
            for v in (
                *(e for span in near for e in span),
                *((lo, hi) if closed else ()),
            )
            if lo <= v <= hi and (closed or lo < v < hi)
        },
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


def fold_slivers(rows: Sequence[Box], line_boxes: Sequence[Box]) -> list[Box]:
    """The tiled `rows` without the slivers among the `line_boxes`.

    See `_fold`; this form drops the origin of each row.
    """
    return _fold(rows, line_boxes)[0]


def _fold(
    rows: Sequence[Box], line_boxes: Sequence[Box]
) -> tuple[list[Box], list[int]]:
    """The rows without the slivers, and the index in `rows` of each kept row.

    A boundary may sit on an end of the removed run when no line crosses it.

    A line stands in the row that holds the most of its height. A run of
    slivers between two rows gives way to one boundary at the free point
    nearest its middle. At an edge of the crop, the next row reaches the
    edge. Without lines, or when each row is a sliver, the rows stay.
    """
    out = [list(r) for r in rows]
    if not line_boxes or not out:
        return out, list(range(len(out)))
    limit = SLIVER_HEIGHT * median(b[3] - b[1] for b in line_boxes)
    held: set[int] = set()
    for box in line_boxes:
        overlaps = [_overlap(r[1], r[3], box[1], box[3]) for r in out]
        best = max(range(len(out)), key=overlaps.__getitem__)
        if overlaps[best] > 0:
            held.add(best)
    spans = [(b[1], b[3]) for b in line_boxes]
    kept: list[Box] = []
    origin: list[int] = []
    top: float | None = None
    for r, row in enumerate(out):
        if r not in held and row[3] - row[1] < limit:
            top = row[1] if top is None else top
            continue
        if top is not None and kept:
            middle = (top + row[1]) / 2
            kept[-1][3] = row[1] = free_point(middle, top, row[1], spans, closed=True)
        elif top is not None:
            row[1] = top
        top = None
        kept.append(row)
        origin.append(r)
    if not kept:
        return out, list(range(len(out)))
    if top is not None:
        kept[-1][3] = out[-1][3]
    return kept, origin


def build_grid(
    detections: Sequence[TableDetection],
    size: tuple[int, int],
    line_boxes: Sequence[Box] = (),
    word_boxes: Sequence[Box] = (),
    value_lines: Sequence[Sequence[Box]] = (),
    text_lines: Sequence[Line] = (),
    wraps: Wraps | None = None,
    borders: Sequence[float | None] | None = None,
) -> TableResult:
    """The cells, rows, and columns of a table crop of `size` (width, height).

    A boundary between two rows avoids the height of each of `line_boxes`,
    and a boundary between two columns the width of each of `word_boxes`:
    the boxes of the text in the crop, and a sliver row between them folds.
    With `wraps`, a body row splits between the rows of `text_lines` that its
    cells hold. Two rows with words at one height in separate columns join.
    Each of `value_lines` holds the word boxes of a line of one value, which
    joins the cells of one row that its words fall in. A crop without a row or
    without a column box gets one that covers it, so the text of the crop
    keeps a cell. `borders` gives the x of each border between two columns of
    the model, or None where the two join; the spanning cells keep the columns
    that they had.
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
    tiled = rows
    rows, origin = _fold(rows, line_boxes)
    cols = tile(suppress(by_label.get(COLUMN, []), COLUMNS), COLUMNS, width, col_spans)
    rows = rows or [full]
    cols = cols or [full]
    headers = _header_rows(rows, by_label.get(COLUMN_HEADER, []))
    spans = _spans(
        rows, cols, by_label.get(SPANNING_CELL, []), [tiled[i] for i in origin]
    )
    if borders is not None:
        cols, spans = _set_borders(cols, spans, borders)
    if wraps is not None:
        cuts = _row_cuts(rows, cols, spans, headers, text_lines, wraps)
        rows, spans, headers = _cut_rows(rows, spans, headers, cuts)
    rows, spans, headers = _join_beside(rows, cols, spans, headers, word_boxes)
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
    rows: Sequence[Box],
    cols: Sequence[Box],
    detections: Sequence[TableDetection],
    row_boxes: Sequence[Box] | None = None,
) -> dict[tuple[int, int], tuple[int, int]]:
    """The (rowspan, colspan) of each spanning cell by its first row and column.

    A spanning cell covers the cells whose centers it holds, and the boxes go
    by falling score. A box that holds one center or none, or a center of a
    cell that a box of a higher score covers, joins nothing. The row centers
    come from `row_boxes`, the rows before a fold moved their edges.
    """
    centers = [
        (b[1] + b[3]) / 2 for b in (row_boxes if row_boxes is not None else rows)
    ]
    spans: dict[tuple[int, int], tuple[int, int]] = {}
    covered: set[tuple[int, int]] = set()
    for detection in sorted(detections, key=lambda d: -d.score):
        x0, y0, x1, y1 = detection.bbox
        inside = [
            (r, c)
            for r, center in enumerate(centers)
            for c, col in enumerate(cols)
            if x0 <= (col[0] + col[2]) / 2 <= x1 and y0 <= center <= y1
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


def _set_borders(
    cols: Sequence[Box], spans: dict[Cell, Cell], borders: Sequence[float | None]
) -> tuple[list[Box], dict[Cell, Cell]]:
    """The columns with their inner `borders`, and the spans by the new columns.

    None joins the columns on its two sides. A spanning cell that held only a
    part of a joined column grows over it. Such a cell of several rows first
    splits into its rows, because the other part holds a value in each row. Two
    cells of one row that then meet in a joined column become one.
    """
    out = [list(cols[0])]
    first, last = [0], [0]
    for c, (border, col) in enumerate(zip(borders, cols[1:], strict=True), 1):
        if border is None:
            out[-1][2] = col[2]
            last[-1] = c
        else:
            out[-1][2] = border
            out.append([border, col[1], col[2], col[3]])
            first.append(c)
            last.append(c)
    column = [n for n, (a, b) in enumerate(zip(first, last)) for _ in range(a, b + 1)]
    moved: dict[Cell, Cell] = {}
    grown: dict[int, Cell] = {}
    # From left to right, so a cell can meet only the one before it in its row.
    for (r, c), (rowspan, colspan) in sorted(spans.items(), key=lambda s: s[0][1]):
        start, end = column[c], column[c + colspan - 1]
        if first[start] == c and last[end] == c + colspan - 1:
            moved[(r, start)] = (rowspan, end - start + 1)
            continue
        for row in range(r, r + rowspan):
            origin, before = grown.get(row, (start, -1))
            origin = origin if before >= start else start
            grown[row] = (origin, end)
            moved[(row, origin)] = (1, end - origin + 1)
    return out, {cell: span for cell, span in moved.items() if span != (1, 1)}


def _text_rows(lines: Sequence[Line]) -> list[int | None]:
    """The row of the text that each line stands in; None in a row of one column.

    In the order of the centers, a line joins the row before it when they
    overlap by `TEXT_ROW_OVERLAP` of the lower height.
    """
    order = sorted(range(len(lines)), key=lambda i: _center(lines[i]["bbox"], ROWS))
    row_of = [0] * len(lines)
    groups: list[list[int]] = []
    top = bottom = 0.0
    for i in order:
        y0, y1 = lines[i]["bbox"][1], lines[i]["bbox"][3]
        overlap = min(y1, bottom) - max(y0, top)
        if groups and overlap >= TEXT_ROW_OVERLAP * min(y1 - y0, bottom - top):
            groups[-1].append(i)
            top, bottom = min(top, y0), max(bottom, y1)
        else:
            groups.append([i])
            top, bottom = y0, y1
        row_of[i] = len(groups) - 1
    columns = [_columns(lines, group) for group in groups]
    return [row if columns[row] >= 2 else None for row in row_of]


def _columns(lines: Sequence[Line], group: Sequence[int]) -> int:
    boxes = sorted((lines[i]["bbox"] for i in group), key=lambda b: b[0])
    gap = COLUMN_GAP * median(b[3] - b[1] for b in boxes)
    count, right = 0, 0.0
    for box in boxes:
        if count == 0 or box[0] - right > gap:
            count += 1
            right = box[2]
        else:
            right = max(right, box[2])
    return count


def _row_cuts(
    rows: Sequence[Box],
    cols: Sequence[Box],
    spans: dict[Cell, Cell],
    headers: set[int],
    lines: Sequence[Line],
    wraps: Wraps,
) -> dict[int, list[float]]:
    """The heights at which each body row splits between two rows of the text.

    Only a row of the text with lines in two cells or more counts. A line
    falls in the cell that holds the most of its area. A row under a cell of
    several rows stays whole, and so do two rows of the text when in each
    column with lines of both the lower line wraps the upper one. A cut
    through the box of a line stays out.
    """
    lines = [line for line in lines if line["text"].strip()]
    text_row = _text_rows(lines)
    owners = _owners(spans)
    cell_of: dict[int, Cell] = {}
    widths: dict[Cell, float] = {}
    held: dict[int, dict[int, list[int]]] = {}
    for i, line in enumerate(lines):
        box = line["bbox"]
        origin = _host(box, rows, cols, owners, spans)
        if origin is None:
            continue
        rowspan, colspan = spans.get(origin, (1, 1))
        cell = _cell_box(rows, cols, origin, (rowspan, colspan))
        cell_of[i] = origin
        # The text width of a column, as the wrap test of the cell text needs.
        key = (origin[1], colspan)
        width = min(box[2] - box[0], cell[2] - cell[0])
        widths[key] = max(widths.get(key, 0.0), width)
        row = text_row[i]
        if row is not None and rowspan == 1:
            held.setdefault(origin[0], {}).setdefault(row, []).append(i)
    spanned = {
        r
        for (first, _), (rowspan, _) in spans.items()
        if rowspan > 1
        for r in range(first, first + rowspan)
    }
    cuts: dict[int, list[float]] = {}
    for r, by_text_row in held.items():
        if r in spanned or r in headers:
            continue
        # A row of the text counts when its lines fall in two cells or more.
        groups = sorted(
            (
                ids
                for ids in by_text_row.values()
                if len({cell_of[i] for i in ids}) >= 2
            ),
            key=lambda ids: min(lines[i]["bbox"][1] for i in ids),
        )
        grouped = {i for ids in groups for i in ids}
        loose = [
            lines[i]["bbox"]
            for i, o in cell_of.items()
            if o[0] == r and i not in grouped
        ]
        edges: list[float] = []
        for upper, lower in pairwise(groups):
            if _wrapped(upper, lower, lines, cell_of, widths, spans, wraps):
                continue
            bottom = max(lines[i]["bbox"][3] for i in upper)
            top = min(lines[i]["bbox"][1] for i in lower)
            cut = (bottom + top) / 2
            if any(b[1] < cut < b[3] for b in loose):
                continue
            if (edges[-1] if edges else rows[r][1]) < cut < rows[r][3]:
                edges.append(cut)
        if edges:
            cuts[r] = edges
    return cuts


def _wrapped(
    upper: Sequence[int],
    lower: Sequence[int],
    lines: Sequence[Line],
    cell_of: dict[int, Cell],
    widths: dict[Cell, float],
    spans: dict[Cell, Cell],
    wraps: Wraps,
) -> bool:
    """Whether each column with lines of both rows of the text holds one value.

    The last upper line and the first lower line of the column decide.
    """
    columns = {cell_of[i][1] for i in upper} & {cell_of[i][1] for i in lower}
    for column in columns:
        last = max(
            (i for i in upper if cell_of[i][1] == column),
            key=lambda i: lines[i]["bbox"][3],
        )
        first = min(
            (i for i in lower if cell_of[i][1] == column),
            key=lambda i: lines[i]["bbox"][1],
        )
        colspan = spans.get(cell_of[last], (1, 1))[1]
        if not wraps(lines[last], lines[first], widths[(column, colspan)]):
            return False
    return bool(columns)


def _cut_rows(
    rows: Sequence[Box],
    spans: dict[Cell, Cell],
    headers: set[int],
    cuts: dict[int, list[float]],
) -> tuple[list[Box], dict[Cell, Cell], set[int]]:
    """The rows split at `cuts`, with the spans and the headers by the new rows.

    A spanning cell of one row repeats in each part of its row.
    """
    out: list[Box] = []
    first: list[int] = []
    for r, row in enumerate(rows):
        first.append(len(out))
        ys = [row[1], *cuts.get(r, []), row[3]]
        out.extend([row[0], top, row[2], bottom] for top, bottom in pairwise(ys))
    first.append(len(out))
    moved: dict[Cell, Cell] = {}
    for (r, c), (rowspan, colspan) in spans.items():
        if rowspan > 1:
            moved[(first[r], c)] = (first[r + rowspan] - first[r], colspan)
            continue
        for part in range(first[r], first[r + 1]):
            moved[(part, c)] = (1, colspan)
    return out, moved, {first[r] for r in headers}


def _join_beside(
    rows: Sequence[Box],
    cols: Sequence[Box],
    spans: dict[Cell, Cell],
    headers: set[int],
    words: Sequence[Box],
) -> tuple[list[Box], dict[Cell, Cell], set[int]]:
    """The rows with the neighbors joined that hold text beside each other.

    Two groups of columns side by side can set their lines at different
    heights, and a boundary for a line of one group then cuts a line of the
    other. Two neighbor rows join when the text of one stands in columns left
    of the text of the other, and the two overlap in height by
    `BESIDE_OVERLAP` of the lower word. A row joins one neighbor at most, and
    the text of a cell comes from one of the two. A header row joins no body
    row.
    """
    owners = _owners(spans)
    held: dict[int, list[tuple[Box, int, int]]] = {}
    for word in words:
        origin = _host(word, rows, cols, owners, spans)
        if origin is None:
            continue
        rowspan, colspan = spans.get(origin, (1, 1))
        for r in range(origin[0], origin[0] + rowspan):
            held.setdefault(r, []).append((word, origin[1], origin[1] + colspan - 1))
    row_of: list[int] = []
    joined = False
    for r in range(len(rows)):
        joined = (
            not joined
            and r > 0
            and (r in headers) == (r - 1 in headers)
            and _beside(held.get(r - 1, []), held.get(r, []))
            and _spans_allow(spans, held, r - 1)
        )
        row_of.append(row_of[-1] if joined else (row_of[-1] + 1 if row_of else 0))
    out: list[Box] = []
    for r, row in enumerate(rows):
        if r and row_of[r] == row_of[r - 1]:
            out[-1][3] = row[3]
        else:
            out.append(list(row))
    moved = {
        (row_of[r], c): (row_of[r + rowspan - 1] - row_of[r] + 1, colspan)
        for (r, c), (rowspan, colspan) in spans.items()
    }
    moved = {cell: span for cell, span in moved.items() if span != (1, 1)}
    return out, moved, {row_of[r] for r in headers}


def _beside(
    upper: Sequence[tuple[Box, int, int]], lower: Sequence[tuple[Box, int, int]]
) -> bool:
    """Whether the words of two rows stand in separate columns at one height."""
    if not upper or not lower:
        return False
    apart = max(last for _, _, last in upper) < min(first for _, first, _ in lower) or (
        max(last for _, _, last in lower) < min(first for _, first, _ in upper)
    )
    if not apart:
        return False
    high = max((box for box, _, _ in upper), key=lambda b: b[3])
    low = min((box for box, _, _ in lower), key=lambda b: (b[1], b[3]))
    return high[3] - low[1] >= BESIDE_OVERLAP * (low[3] - low[1])


def _spans_allow(
    spans: dict[Cell, Cell],
    held: dict[int, list[tuple[Box, int, int]]],
    upper: int,
) -> bool:
    """Whether the row `upper` and the next one can join under the `spans`.

    A cell of several rows holds both rows or none. The cells of one row
    that span columns take no column of a cell or of a word of the other row.
    """
    taken: list[tuple[int, int, int]] = []
    for (r, c), (rowspan, colspan) in spans.items():
        inside = [x for x in (upper, upper + 1) if r <= x < r + rowspan]
        if len(inside) == 1:
            if rowspan > 1:
                return False
            other = 2 * upper + 1 - inside[0]
            if any(a < c + colspan and c <= b for _, a, b in held.get(other, [])):
                return False
            taken.append((inside[0], c, c + colspan))
    return not any(
        a[0] != b[0] and a[1] < b[2] and b[1] < a[2] for a, b in combinations(taken, 2)
    )


def _center(box: Box, axis: Axis) -> float:
    return (box[axis[0]] + box[axis[1]]) / 2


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
    if len(words) < 2:
        return
    owners = _owners(spans)
    hit = set()
    for word in words:
        origin = _host(word, rows, cols, owners, spans)
        if origin is not None:
            hit.add(origin)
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


def _host(
    box: Box,
    rows: Sequence[Box],
    cols: Sequence[Box],
    owners: dict[Cell, Cell],
    spans: dict[Cell, Cell],
) -> Cell | None:
    """The origin of the cell that holds the most of the area of `box`.

    Only the rows and the columns that `box` touches are tried.
    """
    near_rows = [
        r for r, row in enumerate(rows) if _overlap(box[1], box[3], row[1], row[3]) > 0
    ]
    near_cols = [
        c for c, col in enumerate(cols) if _overlap(box[0], box[2], col[0], col[2]) > 0
    ]
    origins = sorted({owners.get((r, c), (r, c)) for r in near_rows for c in near_cols})
    best, best_area = None, 0.0
    for origin in origins:
        area = _area(box, _cell_box(rows, cols, origin, spans.get(origin, (1, 1))))
        if area > best_area:
            best, best_area = origin, area
    return best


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
