"""The join of the detector boxes that belong to one row of a page.

The detector puts a numerator, a denominator, and the text beside the bar into
separate boxes. A reading of these boxes one by one cuts the row into pieces.
`join_quads` puts the parts of such a row into one box and keeps every other
box. All distances are in heights of a usual line of the page. In a table the
parts of a fraction look the same as the values of two rows, so the join serves
pages only.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np

# The widest numerator or denominator.
PART_WIDTH = 12
# The least height of one box over a whole fraction.
TALL = 1.6
# The gap between a numerator and its denominator; a negative one overlaps.
STACK_GAP = (-0.5, 0.35)
# The widest offset of the centers of the two: they share the center of the bar,
# but a box can miss an end of a long part.
CENTER_OFFSET = 1.2
# When every pair of a row is wider than this and no box stands beside a bar,
# the pairs are two lines of text in columns, not fractions.
BARE_WIDTH = 2.5
# The offset of a script from the middle of its line starts at 0.17. A number of
# the line in the margin reaches 0.15.
SCRIPT_OFFSET = 0.16
# The widest gap inside a row with a fraction.
ROW_GAP = 0.7
# The same before another fraction: a sign between two bars has no box.
FRACTION_GAP = 2.0


@dataclass
class Unit:
    """A box, or a numerator with its denominator, as one part of a row."""

    boxes: list[int]
    x0: float
    x1: float
    # The height of the fraction bar, or of the middle of a plain box.
    middle: float
    is_fraction: bool


def line_height(boxes: Any) -> float:
    return float(np.median(boxes[:, 3] - boxes[:, 1]))


def find_stacks(boxes: Any, line: float) -> list[tuple[int, int]]:
    """Pairs of short boxes that touch one above the other, the closest first."""
    x0, y0, x1, y1 = boxes.T
    width, middle = x1 - x0, (y0 + y1) / 2
    short = [int(i) for i in np.flatnonzero(width <= PART_WIDTH * line)]
    found = []
    for i in short:
        for j in short:
            if middle[j] - middle[i] < 0.4 * line:
                continue
            gap = y0[j] - y1[i]
            overlap = min(x1[i], x1[j]) - max(x0[i], x0[j])
            offset = abs(x0[i] + x1[i] - x0[j] - x1[j]) / 2
            if (
                overlap >= 0.6 * min(width[i], width[j])
                and STACK_GAP[0] * line <= gap <= STACK_GAP[1] * line
                and offset <= CENTER_OFFSET * line
            ):
                found.append((abs(gap) + offset, i, j))
    used: set[int] = set()
    stacks = []
    for _, i, j in sorted(found):
        if i not in used and j not in used:
            used |= {i, j}
            stacks.append((i, j))
    return stacks


def find_units(boxes: Any, line: float) -> list[Unit]:
    """The parts of the rows, from left to right."""
    x0, y0, x1, y1 = boxes.T
    stacks = find_stacks(boxes, line)
    stacked = {i for stack in stacks for i in stack}
    units = [
        Unit(
            [i, j],
            min(x0[i], x0[j]),
            max(x1[i], x1[j]),
            (y1[i] + y0[j]) / 2,
            is_fraction=True,
        )
        for i, j in stacks
    ]
    tall = (y1 - y0 >= TALL * line) & (x1 - x0 <= PART_WIDTH * line)
    units += [
        Unit([i], x0[i], x1[i], (y0[i] + y1[i]) / 2, is_fraction=bool(tall[i]))
        for i in range(len(boxes))
        if i not in stacked
    ]
    return sorted(units, key=lambda unit: unit.x0)


def grow_row(start: Unit, rest: list[Unit], line: float) -> list[Unit]:
    """The row of the fraction `start`; its other parts leave `rest`."""
    row, x0, x1, bars = [start], start.x0, start.x1, [start.middle]
    grown = True
    while grown:
        grown = False
        for unit in list(rest):
            gap = max(x0 - unit.x1, unit.x0 - x1)
            limit = FRACTION_GAP if len(unit.boxes) == 2 else ROW_GAP
            if gap > limit * line or gap < -0.6 * max(unit.x1 - unit.x0, line):
                continue
            offset = abs(unit.middle - float(np.mean(bars)))
            if offset > (0.5 if unit.is_fraction else 0.35) * line:
                continue
            rest.remove(unit)
            row.append(unit)
            grown = True
            x0, x1 = min(x0, unit.x0), max(x1, unit.x1)
            if unit.is_fraction:
                bars.append(unit.middle)
    return row


def is_text_in_columns(row: list[Unit], line: float) -> bool:
    return all(
        len(unit.boxes) == 2 and unit.x1 - unit.x0 > BARE_WIDTH * line for unit in row
    )


def add_scripts(rows: list[list[int]], boxes: Any, line: float) -> list[list[int]]:
    """Put a small box at the end of a box of its row into that row.

    A script stands off the middle of its row, and a line number does not.
    """
    x0, y0, x1, y1 = boxes.T
    width, height = x1 - x0, y1 - y0
    row_of = {i: row for row in rows for i in row}
    for i in np.flatnonzero((height < 0.75 * line) & (width < 3 * line)):
        if len(row_of[i]) > 1:
            continue
        beside = np.maximum(x0 - x1[i], x0[i] - x1)
        share = (np.minimum(y1, y1[i]) - np.maximum(y0, y0[i])) / height[i]
        offset = np.abs(y0 + y1 - y0[i] - y1[i]) / 2
        near = (
            (beside <= 0.3 * line)
            & (share >= 0.3)
            & (height > height[i])
            & (offset > SCRIPT_OFFSET * line)
        )
        if near.any():
            row_of[i].clear()
            row_of[i] = row_of[int(np.argmin(np.where(near, beside, np.inf)))]
            row_of[i].append(int(i))
    return [row for row in rows if row]


def find_rows(boxes: Any) -> list[list[int]]:
    """The indices of the boxes of each row; a box without a fraction is alone."""
    line = line_height(boxes)
    rest = find_units(boxes, line)
    rows: list[list[int]] = []
    for unit in list(rest):
        if not unit.is_fraction or unit not in rest:
            continue
        rest.remove(unit)
        row = grow_row(unit, rest, line)
        boxes_of_row = [i for part in row for i in part.boxes]
        # A lone pair is two short lines, one under the other.
        if len(row) > 1 and not is_text_in_columns(row, line):
            rows.append(boxes_of_row)
        else:
            rows += [[i] for i in boxes_of_row]
    rows += [unit.boxes for unit in rest]
    return add_scripts(rows, boxes, line)


def row_frame(row: list[int], boxes: Any, line: float) -> tuple[float, ...]:
    """The frame of the boxes of a row.

    A row that starts with a fraction grows to the left into free space: the
    integral sign there has no box.
    """
    own = boxes[row]
    x0, y0 = own[:, :2].min(0)
    x1, y1 = own[:, 2:].max(0)
    if np.count_nonzero(own[:, 0] < x0 + 0.8 * line) > 1:
        beside = boxes[
            (boxes[:, 2] - boxes[:, 0] > line)
            & (boxes[:, 2] <= x0)
            & (boxes[:, 1] < y1)
            & (boxes[:, 3] > y0)
        ]
        free = x0 - beside[:, 2].max(initial=0.0)
        x0 -= max(0.0, min(line, free - 0.2 * line))
    return x0, y0, x1, y1


def join_quads(quads: Any) -> Any:
    """The quads with one upright frame for the parts of a row with a fraction.

    A lone quad keeps its corners. The array has the shape (N, 4, 2). A page
    with its text turned by 90 degrees has no rows to join.
    """
    if len(quads) == 0:
        return quads
    boxes = np.concatenate([quads.min(1), quads.max(1)], 1).astype(float)
    line = line_height(boxes)
    if line > np.median(boxes[:, 2] - boxes[:, 0]):
        return quads
    joined = []
    for row in find_rows(boxes):
        if len(row) == 1:
            joined.append(quads[row[0]])
            continue
        x0, y0, x1, y1 = row_frame(row, boxes, line)
        joined.append([[x0, y0], [x1, y0], [x1, y1], [x0, y1]])
    return np.array(joined, float)
