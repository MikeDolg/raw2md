"""The column borders of a table that has no text layer.

The structure model can put a border through a word, and each of the two
cells then reads its own part. `fit_borders` takes the words from the image
and moves such a border: to a printed vertical rule between the centers of its
two columns, or else to the point there that cuts the fewest words. The two
columns join when the border still cuts more rows of the text than it parts. A
detected line gives no words, because its box runs over the gaps between them.
A border that cuts no word stays where the model put it.
"""

from __future__ import annotations

from collections.abc import Sequence
from itertools import pairwise
from typing import Any

import cv2
import numpy as np

from raw2md_engine.surya.table_rec.grid import Box
from raw2md_engine.surya.table_rec.schema import TableResult

# The gaps of a line that end a word and a value, in heights of the line. The
# count of the cut words changes by about five percent at most over the ranges
# 0.2 to 0.4 and 0.45 to 0.8.
WORD_GAP = 0.3
VALUE_GAP = 0.6
# A narrower piece, in heights of its line, is a bracket or a bit of a rule.
MIN_WORD = 0.35
# A mark lower and narrower than this share of a line is a dot. A row of dot
# leaders would otherwise read as one word over the border before the number.
DOT = 0.25
# Pixels at 192 DPI by which a border may enter the soft edge of a word.
EDGE = 1.5
# Two pieces stand in one row of the text when their middles are closer than
# this share of the lower one.
SAME_ROW = 0.5
# The least size of a line box in pixels.
MIN_LINE = (3, 6)

# A piece of a printed rule in the image, in pixels at 192 DPI: a stroke longer
# than a letter is high, a thin stroke along a row, or a whole joined grid.
RULE_LENGTH = 60
RULE_THICKNESS = 6
GRID_WIDTH = 150
SPECK_AREA = 6

# A vertical rule marks a border when it runs over this share of the table. At
# 0.1 more words stay cut, and 0.25 misses a rule that runs over two rows.
RULE_SHARE = 0.15
# The shortest piece of such a rule, in pixels and in line heights, and its
# greatest thickness and drift to a side over the table, in pixels.
RULE_PIECE = 20
RULE_LINES = 1.5
RULE_WIDTH = 12
RULE_DRIFT = 4


def fit_borders(
    table: TableResult, strokes: Any, line_boxes: Sequence[Box]
) -> list[float | None] | None:
    """The x of each border between two columns, None where the two join.

    The result is None when no border changes. `strokes` is the mask of the dark
    strokes of the crop, and `line_boxes` are the detected lines. A border stays
    between the centers of its two columns. The words of a cell that spans the
    border do not count.
    """
    columns = [col.bbox for col in table.cols]
    lines = np.array(line_boxes, float).reshape(-1, 4)
    lines = lines[(lines[:, 2:] - lines[:, :2] >= MIN_LINE).all(1)]
    if len(columns) < 2 or len(lines) == 0:
        return None
    height = float(np.median(lines[:, 3] - lines[:, 1]))
    ink = _ink(strokes, height)
    words = _pieces(ink, lines, WORD_GAP)
    values = _pieces(ink, lines, VALUE_GAP)
    centers = [(col[0] + col[2]) / 2 for col in columns]
    borders = [col[2] for col in columns[:-1]]
    rules: list[float] | None = None
    moved = list(borders)
    # The words that a border without a printed rule still cuts.
    cut: dict[int, Any] = {}
    for k, border in enumerate(borders):
        lo, hi = centers[k], centers[k + 1]
        near = _between(_unspanned(table, words, k), lo, hi)
        if not _cuts(near, [border])[0]:
            continue
        if rules is None:
            rules = vertical_rules(strokes, height)
        between = [x for x in rules if lo < x < hi]
        if between:
            moved[k] = min(between, key=lambda x: abs(x - border))
            continue
        near_values = _between(_unspanned(table, values, k), lo, hi)
        ends = np.concatenate([near[:, [0, 2]], near_values[:, [0, 2]]]).ravel()
        ends = np.sort(ends[(lo < ends) & (ends < hi)])
        # Two soft edges can overlap, and only a point between them is free.
        points = np.unique([border, *ends, *(ends[1:] + ends[:-1]) / 2])
        order = np.lexsort(
            (np.abs(points - border), _cuts(near_values, points), _cuts(near, points))
        )
        moved[k] = float(points[order[0]])
        cut[k] = near[_crossed(near, [moved[k]])[0]]
    false = _false_borders(table, [columns[0][0], *moved, columns[-1][2]], cut, values)
    if not false and moved == borders:
        return None
    return [None if k in false else x for k, x in enumerate(moved)]


def _false_borders(
    table: TableResult, edges: Sequence[float], cut: dict[int, Any], values: Any
) -> set[int]:
    """The borders with more rows in their `cut` words than rows that they part.

    `edges` holds the left edge of the table, each border, and the right edge.
    The worst border goes first. Its columns then join, so the next pass counts
    the values of its neighbors over a wider column.
    """
    kept = list(range(len(edges) - 2))
    false: set[int] = set()
    while True:
        worst, excess = None, 0
        for j, k in enumerate(kept):
            if k not in cut or len(cut[k]) == 0:
                continue
            start = edges[kept[j - 1] + 1] if j else edges[0]
            end = edges[kept[j + 1] + 1] if j + 1 < len(kept) else edges[-1]
            at = edges[k + 1]
            free = _unspanned(table, values, k)
            middles = (free[:, 0] + free[:, 2]) / 2
            left = free[(start <= middles) & (middles < at)]
            right = free[(at < middles) & (middles <= end)]
            parted = _same_row(left, right).any(1) & ~_same_row(left, cut[k]).any(1)
            more = _count_rows(cut[k]) - _count_rows(left[parted])
            if more > excess:
                worst, excess = k, more
        if worst is None:
            return false
        kept.remove(worst)
        false.add(worst)


def vertical_rules(strokes: Any, line_height: float) -> list[float]:
    """The x of each printed vertical rule over `RULE_SHARE` of the crop height."""
    height, width = strokes.shape
    piece = int(max(RULE_PIECE, RULE_LINES * line_height))
    if height < piece or width <= 2 * RULE_DRIFT:
        return []
    # A zero border keeps a stroke that touches the edge from reading as longer.
    upright = cv2.morphologyEx(
        strokes,
        cv2.MORPH_OPEN,
        np.ones((piece, 1), np.uint8),
        borderType=cv2.BORDER_CONSTANT,
        borderValue=0,
    )
    _, labels, stats, _ = cv2.connectedComponentsWithStats(upright, connectivity=8)
    thin = stats[:, cv2.CC_STAT_WIDTH] <= RULE_WIDTH
    thin[0] = False
    drift = np.ones((1, 2 * RULE_DRIFT + 1), np.uint8)
    share = cv2.dilate(thin[labels].astype(np.uint8), drift).mean(0)
    found = np.flatnonzero(share >= RULE_SHARE)
    if len(found) == 0:
        return []
    groups = np.split(found, np.flatnonzero(np.diff(found) > 1) + 1)
    return [float(g[share[g] == share[g].max()].mean()) for g in groups]


def _ink(strokes: Any, line_height: float) -> Any:
    """The strokes without the rules of the table, the dots, and the specks."""
    _, labels, stats, _ = cv2.connectedComponentsWithStats(strokes, connectivity=8)
    width = stats[:, cv2.CC_STAT_WIDTH]
    height = stats[:, cv2.CC_STAT_HEIGHT]
    dot = DOT * line_height
    drop = (height > RULE_LENGTH) & (width < height / 4)
    drop |= (width > RULE_LENGTH) & (height < RULE_THICKNESS)
    drop |= (width > GRID_WIDTH) & (height > RULE_LENGTH)
    drop |= stats[:, cv2.CC_STAT_AREA] < SPECK_AREA
    drop |= (width < dot) & (height < dot)
    drop[0] = True
    return ~drop[labels]


def _pieces(ink: Any, lines: Any, gap: float) -> Any:
    """The boxes of the ink in each line, parted at the gaps wider than `gap`."""
    boxes = []
    for x0, y0, x1, y1 in np.maximum(lines, 0).astype(int):
        height = y1 - y0
        # The edges of the box can hold the ink of the lines above and below.
        inside = ink[y0 + height // 8 : y1 - height // 8, x0:x1]
        filled = np.flatnonzero(inside.any(0))
        if len(filled) == 0:
            continue
        breaks = np.flatnonzero(np.diff(filled) > max(2, gap * height))
        starts = x0 + filled[np.r_[0, breaks + 1]]
        ends = x0 + filled[np.r_[breaks, len(filled) - 1]] + 1
        boxes.extend(
            (start, y0, end, y1)
            for start, end in zip(starts, ends, strict=True)
            if end - start > MIN_WORD * height
        )
    return np.array(boxes, float).reshape(-1, 4)


def _unspanned(table: TableResult, pieces: Any, k: int) -> Any:
    """The pieces without those of a cell that spans the border `k`."""
    middles = (pieces[:, 1] + pieces[:, 3]) / 2
    keep = np.ones(len(pieces), bool)
    for cell in table.cells:
        if cell.col_id <= k < cell.col_id + cell.colspan - 1:
            keep &= (middles < cell.bbox[1]) | (middles > cell.bbox[3])
    return pieces[keep]


def _between(pieces: Any, lo: float, hi: float) -> Any:
    return pieces[(pieces[:, 2] > lo) & (pieces[:, 0] < hi)]


def _crossed(pieces: Any, points: Any) -> Any:
    """Whether each of the points (rows) cuts each of the pieces (columns)."""
    at = np.asarray(points, float)[:, None]
    return (pieces[:, 0] + EDGE < at) & (at < pieces[:, 2] - EDGE)


def _cuts(pieces: Any, points: Any) -> Any:
    """How many of the pieces each of the points cuts."""
    return _crossed(pieces, points).sum(1)


def _same_row(a: Any, b: Any) -> Any:
    """Whether each piece of `a` stands in one row of the text with each of `b`."""
    apart = np.abs((a[:, 1] + a[:, 3])[:, None] - (b[:, 1] + b[:, 3])) / 2
    lower = np.minimum((a[:, 3] - a[:, 1])[:, None], b[:, 3] - b[:, 1])
    return apart < SAME_ROW * lower


def _count_rows(pieces: Any) -> int:
    """How many rows of the text the pieces stand in."""
    count = 0
    while len(pieces):
        top = pieces[np.argmin(pieces[:, 1] + pieces[:, 3])]
        pieces = pieces[~_same_row(pieces, top[None])[:, 0]]
        count += 1
    return count
