"""Page layout from PP-DocLayoutV4, with list items from docling-layout-heron.

The predictor reads the page layout for the layout builder: page images in,
one `LayoutResult` per page out, boxes in image pixels. V4 has no class for a
list item, so a donor model gives them. The box rules are plain functions over
the raw boxes of one page, applied in this order: one label per query,
empty boxes dropped, the class map, formula numbers into their equation,
boxes inside a table dropped, the parts of one formula into one equation,
donor boxes into the text boxes, boxes inside a table dropped again, text boxes
split around a box of another class inside, text boxes that their items
cover dropped, pictures cut off the text boxes on their sides, text and
equations of each column top to bottom. A box inside
another box stays unless the outer box is a table, or it is a text box inside
an equation joined from one row.
"""

from __future__ import annotations

import heapq
from collections.abc import Callable
from dataclasses import dataclass, replace
from itertools import permutations
from pathlib import Path
from typing import Any

from PIL import Image

from raw2md_engine.surya.layout.schema import LayoutBox, LayoutResult

# The checkpoint folders under the weights folder of the engine.
CHECKPOINT = "layout/pp-doclayoutv4-2026_12_03"
DONOR_CHECKPOINT = "layout/docling-heron-2026_02_09"

# The reading order decodes over the boxes above DECODE_SCORE; KEEP_SCORE then
# drops boxes without a change to the order of the rest.
DECODE_SCORE = 0.3
KEEP_SCORE = 0.4
# The donor also gives a list item to a whole paragraph and to a numbered
# heading; most of those score below 0.74, and few true list items do.
DONOR_SCORES = {"list_item": 0.74, "code": 0.4, "form": 0.4}

# A formula number is in the row of an equation when they overlap vertically
# by this share of the number height.
NUMBER_ROW_OVERLAP = 0.5
# No later step removes a block inside a table, so the text of a box with this
# share of its area inside a table would repeat.
INSIDE_TABLE = 0.8
# A donor box belongs to the text box that holds this share of its area. One
# donor box replaces its text box only when it covers this share of the text
# box; a smaller lone box marks a part of a paragraph, which stays text.
DONOR_IN_TEXT = 0.7
DONOR_COVERS_TEXT = 0.7
# V4 pads a box by a few pixels on each side, so a one-line item in its own
# box covers less than DONOR_COVERS_TEXT of it. The donor box still replaces
# the text box when no side of it reaches past the donor box by this share of
# the donor height: the strip is padding, not a line. A one-line item leaves
# up to 0.4 of its height; a line left out of a donor box of one or two lines
# leaves more than half, and a taller donor box covers enough anyway.
DONOR_MARGIN = 0.5
# Two donor boxes that each hold this share of the other frame one item.
# Distinct items of one list overlap by their padding only.
DONOR_SAME = 0.9
# The engine can give a line inside a picture and a text box to the picture,
# which renders none of its lines. A picture gives up the strip of each side
# that a text box reaches into by at most this share of the picture side; a
# box deeper inside is a label of the drawing. Most figure captions inside a
# picture box reach 0.2 of its height or less.
PICTURE_EDGE = 0.25
PICTURE_LABELS = frozenset({"Picture", "Figure"})
# The labels whose lines the body renders.
TEXT_LABELS = frozenset(
    {
        "Text",
        "ListItem",
        "SectionHeader",
        "Caption",
        "Footnote",
        "Code",
        "Form",
        "TableOfContents",
    }
)

FORMULA_NUMBER = "formula_number"

# V4 can give one formula as several equation boxes: one per line, or the
# formula and its condition side by side. Two equation boxes join when they
# share a row in one column, or when one stands right above the other with a
# gap of at most STACK_GAP of the shorter height. The boxes of the lines of
# one formula touch or overlap, because V4 pads each box; separate formulas
# in a list leave 0.1 to 0.3 of a line between their boxes.
STACK_GAP = 0.05
# A text box with this share of its area inside an equation joined from one
# row is a part of that row, such as a label between a formula and its
# condition.
INSIDE_ROW = 0.8
# A box of another class inside a text box loses the lines of its strip to the
# text box: the engine gives a line to the box that overlaps it most, and the
# text box overlaps each line of that box at least as much. The text box splits above and below a box with INSIDE_TEXT of its area
# inside that spans SPLIT_WIDTH of the text width; a narrower box can have
# lines beside it. A part lower than SPLIT_PART of the height of the boxes
# inside is padding, not a line.
INSIDE_TEXT = 0.8
SPLIT_WIDTH = 0.5
SPLIT_PART = 0.5

# The boxes that cover a text box as its parts, such as the items of a list.
# Their frames span this share of the text box width, and the gaps between
# them are at most CONTAINER_PAD pixels: V4 padding, not a line of text.
CONTAINED_LABELS = frozenset({"Text", "ListItem", "Code", "Form"})
CONTAINER_WIDTH = 0.8
CONTAINER_PAD = 6.0

# The engine label of each V4 class. None: no block, because a text line
# carries an inline formula. FORMULA_NUMBER goes to its equation instead.
CLASSES: dict[str, str | None] = {
    "text": "Text",
    "abstract": "Text",
    "vertical_text": "Text",
    "reference": "Text",
    "reference_content": "ListItem",
    "aside_text": "PageHeader",
    "header": "PageHeader",
    "header_image": "PageHeader",
    "footer": "PageFooter",
    "footer_image": "PageFooter",
    "number": "PageFooter",
    "paragraph_title": "SectionHeader",
    "doc_title": "SectionHeader",
    "figure_title": "Caption",
    "content": "TableOfContents",
    "table": "Table",
    "image": "Picture",
    "seal": "Picture",
    "chart": "Figure",
    "display_formula": "Equation",
    "footnote": "Footnote",
    "vision_footnote": "Footnote",
    "algorithm": "Code",
    "inline_formula": None,
}

# The engine label of each donor class that V4 lacks; the other classes drop.
DONOR_CLASSES = {"list_item": "ListItem", "code": "Code", "form": "Form"}

# The boxes whose order inside one column the body follows.
FLOW_LABELS = TEXT_LABELS | {"Equation"}
# Two boxes stand in one column when they overlap horizontally by this share
# of the narrower one.
COLUMN_OVERLAP = 0.5
# Two boxes stand one above the other when they share at most this share of
# the shorter height.
ROW_OVERLAP = 0.5
# A box over two boxes side by side, each under this share of its width,
# spans two columns. Such a box keeps its place in the reading order.
SPAN_SHARE = 0.25

_BATCH_SIZE = 8

Bbox = tuple[float, float, float, float]
Polygon = tuple[tuple[float, float], ...]


@dataclass(frozen=True)
class RawBox:
    """One label of one V4 query; a query can carry several labels."""

    label: str
    score: float
    box: Bbox
    polygon: Polygon
    order: int


@dataclass(frozen=True)
class DonorBox:
    """One label of one donor query."""

    label: str
    score: float
    box: Bbox


@dataclass(frozen=True)
class PageBox:
    """A box with its engine label and its reading position."""

    label: str
    position: int
    box: Bbox
    polygon: Polygon
    score: float
    numbered: bool = False


def _area(box: Bbox) -> float:
    return max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])


def _share_inside(inner: Bbox, outer: Bbox) -> float:
    area = _area(inner)
    if area == 0:
        return 0.0
    width = min(inner[2], outer[2]) - max(inner[0], outer[0])
    height = min(inner[3], outer[3]) - max(inner[1], outer[1])
    return max(0.0, width) * max(0.0, height) / area


def _rectangle(box: Bbox) -> Polygon:
    x0, y0, x1, y1 = box
    return ((x0, y0), (x1, y0), (x1, y1), (x0, y1))


def best_labels(raw: list[RawBox]) -> list[RawBox]:
    """The best label of each query at KEEP_SCORE or above, in reading order."""
    best: dict[int, RawBox] = {}
    for box in raw:
        if box.score < KEEP_SCORE:
            continue
        if box.order not in best or box.score > best[box.order].score:
            best[box.order] = box
    return [best[order] for order in sorted(best)]


def _page_box(raw: RawBox, label: str) -> PageBox:
    return PageBox(label, raw.order, raw.box, raw.polygon, raw.score)


def _row_gap(number: Bbox, equation: Bbox) -> float | None:
    """The horizontal gap from the number center to an equation of its row."""
    height = number[3] - number[1]
    overlap = min(number[3], equation[3]) - max(number[1], equation[1])
    if overlap < NUMBER_ROW_OVERLAP * height:
        return None
    center = (number[0] + number[2]) / 2
    return max(equation[0] - center, center - equation[2], 0.0)


def attach_number(boxes: list[PageBox], number: PageBox) -> list[PageBox]:
    """Grow the nearest equation of the number row over it, or keep it as text."""
    gaps = [
        (gap, index)
        for index, box in enumerate(boxes)
        if box.label == "Equation"
        and (gap := _row_gap(number.box, box.box)) is not None
    ]
    if not gaps:
        return [*boxes, replace(number, label="Text")]
    _, index = min(gaps)
    target = boxes[index]
    grown = (
        min(target.box[0], number.box[0]),
        min(target.box[1], number.box[1]),
        max(target.box[2], number.box[2]),
        max(target.box[3], number.box[3]),
    )
    result = list(boxes)
    result[index] = replace(target, box=grown, polygon=_rectangle(grown), numbered=True)
    return result


def _union(a: Bbox, b: Bbox) -> Bbox:
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def _one_row(a: Bbox, b: Bbox) -> bool:
    shared = min(a[3], b[3]) - max(a[1], b[1])
    return shared > ROW_OVERLAP * min(a[3] - a[1], b[3] - b[1])


def _joins(first: PageBox, second: PageBox, boxes: list[PageBox]) -> bool:
    """True when two equation boxes are parts of one formula.

    Two numbered parts are two formulas. A row joins unless it spans two
    columns. A lower box with a text box beside it, such as its own label,
    starts a formula of its own.
    """
    if first.numbered and second.numbered:
        return False
    a, b = first.box, second.box
    if _one_row(a, b):
        others = [
            box.box
            for box in boxes
            if box.label in FLOW_LABELS and box is not first and box is not second
        ]
        return not _straddles(len(others), [*others, _union(a, b)])
    if not _one_column(a, b):
        return False
    upper, lower = sorted((a, b), key=lambda box: box[1] + box[3])
    if lower[1] - upper[3] > STACK_GAP * min(a[3] - a[1], b[3] - b[1]):
        return False
    return not any(
        box.label in TEXT_LABELS
        and _one_row(box.box, lower)
        and not _one_column(box.box, lower)
        for box in boxes
    )


def _joinable(boxes: list[PageBox]) -> tuple[int, int] | None:
    equations = [i for i, box in enumerate(boxes) if box.label == "Equation"]
    for n, first in enumerate(equations):
        for second in equations[n + 1 :]:
            if _joins(boxes[first], boxes[second], boxes):
                return first, second
    return None


def join_equations(boxes: list[PageBox]) -> list[PageBox]:
    """Join the equation boxes of one formula into one box.

    The joined box takes the earlier position; a text box inside a box joined
    from one row goes with it.
    """
    result = list(boxes)
    while (pair := _joinable(result)) is not None:
        first, second = (result[index] for index in pair)
        row = _one_row(first.box, second.box)
        joined_box = _union(first.box, second.box)
        joined = replace(
            first,
            position=min(first.position, second.position),
            box=joined_box,
            polygon=_rectangle(joined_box),
            score=max(first.score, second.score),
            numbered=first.numbered or second.numbered,
        )
        result = [
            joined if index == pair[0] else box
            for index, box in enumerate(result)
            if index != pair[1]
            and not (
                row
                and box.label == "Text"
                and _share_inside(box.box, joined_box) >= INSIDE_ROW
            )
        ]
    return result


def drop_inside_tables(boxes: list[PageBox]) -> list[PageBox]:
    tables = [box.box for box in boxes if box.label == "Table"]
    return [
        box
        for box in boxes
        if box.label == "Table"
        or all(_share_inside(box.box, table) < INSIDE_TABLE for table in tables)
    ]


def _owner(donor: DonorBox, boxes: list[PageBox]) -> int | None:
    """The smallest text box that holds DONOR_IN_TEXT of the donor box.

    V4 can give a list both as one text box and as a box for each item inside
    it. The donor box goes to the item box, not to the list box, or the two
    would hold one item twice. A donor box inside a flow box of another class
    drops: V4 already gives that item a box of its own.
    """
    held = [
        (_area(box.box), index)
        for index, box in enumerate(boxes)
        if box.label in FLOW_LABELS
        and _share_inside(donor.box, box.box) >= DONOR_IN_TEXT
    ]
    if any(boxes[index].label != "Text" for _, index in held):
        return None
    return min(held)[1] if held else None


def _owned_donors(
    donors: list[DonorBox], boxes: list[PageBox]
) -> list[tuple[DonorBox, int]]:
    """The eligible donor boxes with their text box, best box of one item.

    The donor post-processing can return one query under several labels, and
    two queries can find one item with frames a pixel apart. Two such boxes
    would count as two parts of a text box, so the one of the higher score
    stays. Only a box that has a text box can displace another.
    """
    eligible = sorted(
        (
            donor
            for donor in donors
            if donor.label in DONOR_CLASSES and donor.score >= DONOR_SCORES[donor.label]
        ),
        key=lambda donor: -donor.score,
    )
    best: list[tuple[DonorBox, int]] = []
    for donor in eligible:
        index = _owner(donor, boxes)
        if index is None or any(_same_box(donor.box, kept.box) for kept, _ in best):
            continue
        best.append((donor, index))
    return best


def _same_box(a: Bbox, b: Bbox) -> bool:
    return _share_inside(a, b) >= DONOR_SAME and _share_inside(b, a) >= DONOR_SAME


def _fills(donor: Bbox, text: Bbox) -> bool:
    """True when a lone donor box stands for its whole text box."""
    if _share_inside(text, donor) >= DONOR_COVERS_TEXT:
        return True
    margin = max(
        donor[0] - text[0], donor[1] - text[1], text[2] - donor[2], text[3] - donor[3]
    )
    return margin < DONOR_MARGIN * (donor[3] - donor[1])


def apply_donor(boxes: list[PageBox], donors: list[DonorBox]) -> list[PageBox]:
    """Donor boxes replace or split the text box that holds them.

    The parts take the position of the text box, top to bottom. A donor box
    outside every text box drops.
    """
    parts: dict[int, list[DonorBox]] = {}
    for donor, index in _owned_donors(donors, boxes):
        parts.setdefault(index, []).append(donor)
    result: list[PageBox] = []
    for index, text in enumerate(boxes):
        held = parts.get(index, [])
        if not held or (len(held) == 1 and not _fills(held[0].box, text.box)):
            result.append(text)
            continue
        result.extend(
            PageBox(
                DONOR_CLASSES[donor.label],
                text.position,
                donor.box,
                _rectangle(donor.box),
                donor.score,
            )
            for donor in sorted(held, key=lambda donor: donor.box[1])
        )
    return result


def _inside(
    text: Bbox, boxes: list[PageBox], labels: Callable[[str], bool], width: float
) -> list[Bbox]:
    """The boxes of the labels in the text box that span `width` of its width."""
    x0, _, x1, _ = text
    return sorted(
        (
            box.box
            for box in boxes
            if labels(box.label)
            and _share_inside(box.box, text) >= INSIDE_TEXT
            and box.box[2] - box.box[0] >= width * (x1 - x0)
        ),
        key=lambda box: box[1],
    )


def _free_strips(
    text: Bbox, inside: list[Bbox], pad: float | None = None
) -> list[tuple[float, float]]:
    """The strips of the text box above, between, and below the boxes inside.

    A strip lower than half the lowest box inside, or than `pad`, is padding.
    """
    _, top, _, bottom = text
    thin = SPLIT_PART * min(box[3] - box[1] for box in inside)
    if pad is not None:
        thin = min(thin, pad)
    edges: list[tuple[float, float]] = []
    for box in inside:
        if box[1] - top >= thin:
            edges.append((top, box[1]))
        top = max(top, box[3])
    if bottom - top >= thin:
        edges.append((top, bottom))
    return edges


def _split(text: PageBox, boxes: list[PageBox]) -> list[PageBox]:
    """The parts of a text box above, between, and below the boxes inside it."""
    if text.label != "Text":
        return [text]
    inside = _inside(text.box, boxes, lambda label: label != "Text", SPLIT_WIDTH)
    if not inside:
        return [text]
    x0, _, x1, _ = text.box
    edges = _free_strips(text.box, inside)
    if not edges:
        return [text]
    return [
        replace(text, box=(x0, y0, x1, y1), polygon=_rectangle((x0, y0, x1, y1)))
        for y0, y1 in edges
    ]


def split_texts(boxes: list[PageBox]) -> list[PageBox]:
    """Split each text box around the wide boxes of another class inside it.

    The parts keep the position of the text box. A text box that a box inside
    covers whole stays: no part of it holds a line.
    """
    return [part for box in boxes for part in _split(box, boxes)]


def _holds_items(text: PageBox, boxes: list[PageBox]) -> bool:
    if text.label != "Text":
        return False
    parts = [
        box
        for box in boxes
        if _area(box.box) < _area(text.box) or box.label == "ListItem"
    ]
    inside = _inside(text.box, parts, CONTAINED_LABELS.__contains__, CONTAINER_WIDTH)
    return bool(inside) and not _free_strips(text.box, inside, CONTAINER_PAD)


def drop_containers(boxes: list[PageBox]) -> list[PageBox]:
    """Drop each text box that smaller text and item boxes inside it cover.

    V4 can give a list as one text box and each item as another inside it.
    The engine gives a line that two boxes hold whole to the earlier one, so
    the list box would take the lines of its items.
    """
    return [box for box in boxes if not _holds_items(box, boxes)]


def _side_cut(text: Bbox, picture: Bbox) -> tuple[int, float] | None:
    """The bbox index and the new value that cut the picture off the text box.

    The cut takes the side that the text box reaches least deep into, and only
    when that depth is at most PICTURE_EDGE of the picture side.
    """
    if _share_inside(text, picture) == 0:
        return None
    width = picture[2] - picture[0]
    height = picture[3] - picture[1]
    depth, index, value = min(
        ((text[3] - picture[1]) / height, 1, text[3]),
        ((picture[3] - text[1]) / height, 3, text[1]),
        ((text[2] - picture[0]) / width, 0, text[2]),
        ((picture[2] - text[0]) / width, 2, text[0]),
    )
    return (index, value) if depth <= PICTURE_EDGE else None


def cut_pictures(boxes: list[PageBox]) -> list[PageBox]:
    """Cut each picture off the text boxes that reach into its sides.

    The text of such a box would go to the picture, and the strip it takes
    holds that text. Each cut takes at most PICTURE_EDGE of a side, so the
    cuts of opposite sides never cross.
    """
    texts = [box.box for box in boxes if box.label in TEXT_LABELS]
    result: list[PageBox] = []
    for box in boxes:
        if box.label not in PICTURE_LABELS:
            result.append(box)
            continue
        edges = list(box.box)
        for text in texts:
            if (cut := _side_cut(text, box.box)) is None:
                continue
            index, value = cut
            edges[index] = (
                max(edges[index], value) if index < 2 else min(edges[index], value)
            )
        if edges == list(box.box):
            result.append(box)
            continue
        cut_box: Bbox = (edges[0], edges[1], edges[2], edges[3])
        result.append(replace(box, box=cut_box, polygon=_rectangle(cut_box)))
    return result


def _x_overlap(a: Bbox, b: Bbox) -> float:
    return min(a[2], b[2]) - max(a[0], b[0])


def _one_column(a: Bbox, b: Bbox) -> bool:
    narrower = min(a[2] - a[0], b[2] - b[0])
    return narrower > 0 and _x_overlap(a, b) >= COLUMN_OVERLAP * narrower


def _above(a: Bbox, b: Bbox) -> bool:
    """True when a stands above b; the centers make the relation acyclic."""
    shared = min(a[3], b[3]) - max(a[1], b[1])
    shorter = min(a[3] - a[1], b[3] - b[1])
    return a[1] + a[3] < b[1] + b[3] and shared <= ROW_OVERLAP * shorter


def _straddling(rects: list[Bbox]) -> set[int]:
    """The boxes that belong to two columns.

    Such a box spans two boxes side by side, each under SPAN_SHARE of its
    width, as a title over two columns does. Or it lies in two boxes that are
    not one column, each over COLUMN_OVERLAP of its width, as an equation
    number in the gutter does under an equation that reaches into the next
    column.
    """
    straddles = _straddle_test(rects)
    return {index for index in range(len(rects)) if straddles(index)}


def _straddles(index: int, rects: list[Bbox]) -> bool:
    """True when the box `index` belongs to two columns, as `_straddling` reads it."""
    return _straddle_test(rects)(index)


def _straddle_test(rects: list[Bbox]) -> Callable[[int], bool]:
    """The straddle test of one box, which reads the relations of others lazily."""
    apart_of: dict[int, set[int]] = {}
    side_of: dict[int, set[int]] = {}

    def apart(other: int) -> set[int]:
        if other not in apart_of:
            apart_of[other] = {
                n for n, rect in enumerate(rects) if not _one_column(rects[other], rect)
            }
        return apart_of[other]

    def side(other: int) -> set[int]:
        if other not in side_of:
            side_of[other] = {
                n
                for n in apart(other)
                if not (
                    _above(rects[other], rects[n]) or _above(rects[n], rects[other])
                )
            }
        return side_of[other]

    def straddles(index: int) -> bool:
        box = rects[index]
        shares = {
            other: _x_overlap(box, rect) / (box[2] - box[0])
            for other, rect in enumerate(rects)
            if other != index
        }
        wide = {other for other, share in shares.items() if share >= SPAN_SHARE}
        deep = {other for other, share in shares.items() if share >= COLUMN_OVERLAP}
        return any(not side(other).isdisjoint(wide) for other in wide) or any(
            not apart(other).isdisjoint(deep) for other in deep
        )

    return straddles


def _column_order(rects: list[Bbox]) -> list[int]:
    """The indices of the boxes, top to bottom inside each column.

    A box goes as early as the boxes above it in its column allow, so the
    given order holds between columns and wherever it already runs down.
    """
    followers: list[list[int]] = [[] for _ in rects]
    waiting = [0] * len(rects)
    for upper, lower in permutations(range(len(rects)), 2):
        if _one_column(rects[upper], rects[lower]) and _above(
            rects[upper], rects[lower]
        ):
            followers[upper].append(lower)
            waiting[lower] += 1
    ready = [index for index, count in enumerate(waiting) if count == 0]
    order: list[int] = []
    while ready:
        index = heapq.heappop(ready)
        order.append(index)
        for lower in followers[index]:
            waiting[lower] -= 1
            if waiting[lower] == 0:
                heapq.heappush(ready, lower)
    return order


def order_columns(boxes: list[PageBox]) -> list[PageBox]:
    """The boxes in reading order, the flow boxes of each column top to bottom.

    V4 can read a lower box of a column before a higher one. The flow boxes
    trade places among themselves and take the positions they land on; a box
    that straddles columns and every other box keep their place. The sort by
    position is stable, so the parts of a split text box keep their order.
    """
    ordered = sorted(boxes, key=lambda box: box.position)
    flow = [i for i, box in enumerate(ordered) if box.label in FLOW_LABELS]
    straddling = _straddling([ordered[i].box for i in flow])
    slots = [i for n, i in enumerate(flow) if n not in straddling]
    result = list(ordered)
    for column in _columns([ordered[i].box for i in slots]):
        column_slots = [slots[n] for n in column]
        sub_order = _column_order([ordered[slot].box for slot in column_slots])
        for slot, index in zip(column_slots, sub_order, strict=True):
            moved = ordered[column_slots[index]]
            result[slot] = replace(moved, position=ordered[slot].position)
    return result


def _columns(rects: list[Bbox]) -> list[list[int]]:
    """The indices of the boxes grouped by column, each group in given order.

    A group is a set of boxes linked by `_one_column`; a column keeps its own
    reading-order slots, so a move inside one never shifts another column.
    """
    parent = list(range(len(rects)))

    def find(n: int) -> int:
        while parent[n] != n:
            parent[n] = parent[parent[n]]
            n = parent[n]
        return n

    for a, b in permutations(range(len(rects)), 2):
        if _one_column(rects[a], rects[b]):
            parent[find(a)] = find(b)
    groups: dict[int, list[int]] = {}
    for n in range(len(rects)):
        groups.setdefault(find(n), []).append(n)
    return list(groups.values())


def page_boxes(raw: list[RawBox], donors: list[DonorBox]) -> list[LayoutBox]:
    """The engine boxes of one page from its raw V4 and donor boxes."""
    boxes: list[PageBox] = []
    numbers: list[PageBox] = []
    for box in best_labels(raw):
        if _area(box.box) == 0:
            continue
        if box.label == FORMULA_NUMBER:
            numbers.append(_page_box(box, FORMULA_NUMBER))
        elif (label := CLASSES[box.label]) is not None:
            boxes.append(_page_box(box, label))
    for number in numbers:
        boxes = attach_number(boxes, number)
    boxes = join_equations(drop_inside_tables(boxes))
    # A donor box can stand in a table even when its text box did not.
    boxes = split_texts(drop_inside_tables(apply_donor(boxes, donors)))
    boxes = drop_containers(boxes)
    return [
        LayoutBox(
            polygon=[list(point) for point in box.polygon],
            label=box.label,
            position=box.position,
            top_k={box.label: box.score},
            confidence=box.score,
        )
        for box in order_columns(cut_pictures(boxes))
    ]


def _as_list(values: Any) -> list[Any]:
    return values.tolist() if hasattr(values, "tolist") else list(values)


def raw_boxes(result: dict[str, Any], id2label: dict[int, str]) -> list[RawBox]:
    """The raw boxes of one page from the post-processing of `transformers`."""
    return [
        RawBox(
            label=id2label[int(label)],
            score=float(score),
            box=tuple(float(value) for value in box),
            polygon=tuple((float(x), float(y)) for x, y in polygon),
            order=int(order),
        )
        for label, score, box, polygon, order in zip(
            _as_list(result["labels"]),
            _as_list(result["scores"]),
            _as_list(result["boxes"]),
            _as_list(result["polygon_points"]),
            _as_list(result["order_seq"]),
            strict=True,
        )
    ]


def donor_boxes(result: dict[str, Any], id2label: dict[int, str]) -> list[DonorBox]:
    """The raw boxes of one page from the post-processing of the donor."""
    return [
        DonorBox(
            label=id2label[int(label)],
            score=float(score),
            box=tuple(float(value) for value in box),
        )
        for label, score, box in zip(
            _as_list(result["labels"]),
            _as_list(result["scores"]),
            _as_list(result["boxes"]),
            strict=True,
        )
    ]


@dataclass(frozen=True)
class Detector:
    """An object detection model of `transformers` with its image processor."""

    model: Any
    processor: Any

    @classmethod
    def load(cls, path: Path, device: str, dtype: Any) -> Detector:
        from transformers import AutoImageProcessor, AutoModelForObjectDetection

        processor = AutoImageProcessor.from_pretrained(path)
        model = AutoModelForObjectDetection.from_pretrained(
            path, dtype=dtype, use_kernels=False
        )
        return cls(model.to(device).eval(), processor)

    @property
    def id2label(self) -> dict[int, str]:
        return dict(self.model.config.id2label)

    def __call__(
        self, images: list[Image.Image], device: str, dtype: Any
    ) -> list[dict[str, Any]]:
        """The post-processed boxes of each image, in image pixels."""
        import torch

        inputs = self.processor(images=images, return_tensors="pt")
        pixel_values = inputs["pixel_values"].to(device, dtype)
        with torch.inference_mode():
            outputs = self.model(pixel_values=pixel_values)
        return list(
            self.processor.post_process_object_detection(
                outputs,
                threshold=DECODE_SCORE,
                target_sizes=[(image.height, image.width) for image in images],
            )
        )


class V4LayoutPredictor:
    """Reads the layout of pages with V4 and the list items of the donor."""

    def __init__(
        self, layout: Detector, donor: Detector, device: str, dtype: Any
    ) -> None:
        self.layout = layout
        self.donor = donor
        self.device = device
        self.dtype = dtype
        self.disable_tqdm = False

    @classmethod
    def load(cls, device: str | None = None, dtype: Any = None) -> V4LayoutPredictor:
        import torch

        from raw2md_engine.surya.settings import settings

        if settings.MODEL_DIR is None:
            raise RuntimeError("the folder of the engine weights is not set")
        device = device or settings.TORCH_DEVICE_MODEL
        dtype = dtype or torch.float32
        layout, donor = (
            Detector.load(Path(settings.MODEL_DIR) / checkpoint, device, dtype)
            for checkpoint in (CHECKPOINT, DONOR_CHECKPOINT)
        )
        return cls(layout, donor, device, dtype)

    def _detect(self, images: list[Image.Image]) -> list[list[LayoutBox]]:
        layout = self.layout(images, self.device, self.dtype)
        donor = self.donor(images, self.device, self.dtype)
        return [
            page_boxes(
                raw_boxes(page, self.layout.id2label),
                donor_boxes(items, self.donor.id2label),
            )
            for page, items in zip(layout, donor, strict=True)
        ]

    def __call__(
        self, images: list[Image.Image], batch_size: int = _BATCH_SIZE, top_k: int = 5
    ) -> list[LayoutResult]:
        from tqdm import tqdm

        images = [
            image if image.mode == "RGB" else image.convert("RGB") for image in images
        ]
        pages: list[list[LayoutBox]] = []
        for start in tqdm(
            range(0, len(images), batch_size),
            desc="Recognizing Layout",
            disable=self.disable_tqdm,
        ):
            pages.extend(self._detect(images[start : start + batch_size]))
        return [
            LayoutResult(bboxes=boxes, image_bbox=[0, 0, image.width, image.height])
            for boxes, image in zip(pages, images, strict=True)
        ]
