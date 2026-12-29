"""The entries of a printed contents and their depths, from its text lines.

The input is the lines that `table_output` gives for the block: the text, the
frame, and the characters with their frames. The module needs no model.
"""

import re
from dataclasses import dataclass
from itertools import pairwise

import numpy as np

# The page that closes an entry: a number, a range or a chapter-page pair, an
# appendix page (`A-3`), or a roman folio of the front matter in one case.
_ROMAN = r"(?=[ivxl])(?:xl|l?x{0,3})(?:ix|iv|v?i{0,3})"
_PAGE = r"(?:\d{1,4}(?:[-–]\d{1,4})?|[A-Z]{1,2}-\d{1,3}" rf"|{_ROMAN}|{_ROMAN.upper()})"
# A space, a run of leader marks, or both stand before the page. One mark alone
# is a part of the word (`v.2`, `3.1`).
PAGE_END = re.compile(
    r"(?P<gap>^|\s*(?:[-–—]\s*){3,}|\s[\s.·•…_]*|[.·•…_][\s.·•…_]+|…)"
    rf"(?P<page>{_PAGE})\s*$"
)
_LEADER = re.compile(r"\s*(?:[.·•…_]\s*){4,}|\s*(?:[-–—]\s*){4,}")
_LEADER_END = re.compile(rf"(?:{_LEADER.pattern})$")

# A page that touches the last letter or the closing mark of its title.
_GLUED_PAGE = re.compile(r"^(.*(?:[^\W\d_]|[)\]\"'»”’]))(\d{1,4})$")

_BULLET = re.compile(r"^[•▪◦‣●○■]\s*")
_SECTION = re.compile(r"^\W*(\d+(?:\.\d+)+|[A-Z](?:\.\d+)+)\.?(?=\s|$|[^\W\d])")
_CHAPTER = re.compile(r"^(\d+)\.?(?=\s|$)")

# The end-of-line hyphen of the text layer.
_LAYER_HYPHEN = "\x02"

# Two left edges are one indent within this share of the line height.
INDENT_TOLERANCE = 0.4
# A row that wraps is at least this long, as a share of the contents width.
_WRAP_MIN_WIDTH = 0.6
# The right edges of the page numbers differ by less than this many heights.
PAGE_EDGE_TOLERANCE = 1.5
_GLUED_EDGE_TOLERANCE = 0.2


@dataclass
class ContentsRow:
    """One printed row of a contents."""

    text: str
    left: float
    top: float
    bottom: float
    # The right edge of the title, without the leader and the page.
    right: float
    first_word_width: float
    page: str | None = None
    page_right: float = 0.0
    # A dot leader leads to the page.
    led: bool = False
    # The row ends on a page or on a leader, so no title goes on below it.
    closed: bool = False
    # A section number or a bullet: the row starts an entry.
    opens: bool = False


@dataclass
class PrintedEntry:
    """One entry: the texts of its printed rows and the left edge of the first."""

    rows: list[str]
    left: float


# The depth of each section number seen so far in one contents.
NumberDepths = dict[tuple[str, ...], int]


@dataclass
class _Level:
    left: float
    depth: int
    # The depth of a chapter in the tree that the number of the entry belongs to.
    chapter_depth: int


def printed_entries(lines: list[dict]) -> tuple[list[PrintedEntry], float]:
    """The entries of a contents, top to bottom, and the tolerance of an indent.

    A row goes on in the next one while it has no page and either the first
    word below did not fit into it, or the row below stands at the indent that
    this contents gives to its continuations.
    """
    if not lines:
        return [], 0.0
    height = float(np.median([_height(line["bbox"]) for line in lines]))
    tolerance = INDENT_TOLERANCE * height
    rows = [_read_row(row) for row in group_rows(lines)]
    _fit_page_column(rows, height)
    rows = _join_lone_pages([row for row in rows if row.text])

    gaps = [below.top - above.bottom for above, below in pairwise(rows)]
    widest_gap = float(np.median(gaps)) + height if gaps else height

    entries = []
    for idx, row in enumerate(rows):
        if (
            idx
            and not rows[idx - 1].closed
            and not row.opens
            and (
                _is_hanging(rows, idx, tolerance)
                or _wraps(rows, idx, entries[-1].left - tolerance, widest_gap)
            )
        ):
            entries[-1].rows.append(row.text)
        else:
            entries.append(PrintedEntry([row.text], row.left))
    return entries, tolerance


def group_rows(lines: list[dict]) -> list[list[dict]]:
    """The lines that stand on one printed row, top to bottom, left to right."""
    rows = []
    for line in sorted(lines, key=lambda line: line["bbox"][1] + line["bbox"][3]):
        _, top, _, bottom = line["bbox"]
        for row in reversed(rows[-3:]):
            row_top = min(other["bbox"][1] for other in row)
            row_bottom = max(other["bbox"][3] for other in row)
            shared = min(row_bottom, bottom) - max(row_top, top)
            smaller = min(row_bottom - row_top, bottom - top)
            # A tall mark, such as a brace, spans several rows and joins none.
            tall = bottom - top >= 2.2 * (row_bottom - row_top)
            if shared > 0.5 * smaller and not tall:
                row.append(line)
                break
        else:
            rows.append([line])
    return [sorted(row, key=lambda line: line["bbox"][0]) for row in rows]


def entry_depths(
    entries: list[tuple[str, float]], tolerance: float, known: NumberDepths
) -> list[int]:
    """The depth of each entry, from its section number or its left edge.

    A dotted number stands under its parent, else beside the last number of its
    length, else where its length puts it. Any other entry takes its depth from
    its indent. `known` carries the sections of the previous blocks.
    """
    depths = []
    levels: list[_Level] = []
    for text, left in entries:
        number = section_number(text)
        closed = []
        while levels and left < levels[-1].left - tolerance:
            closed.append(levels.pop())
        same = [level for level in levels if left <= level.left + tolerance]
        if same:
            depth = same[0].depth
            if number and len(number) == 1:
                depth = same[0].chapter_depth
        elif levels:
            depth = levels[-1].depth + 1
        else:
            depth = max(min((level.depth for level in closed), default=0) - 1, 0)

        if number and len(number) > 1:
            beside = [d for other, d in known.items() if len(other) == len(number)]
            if number[:-1] in known:
                depth = known[number[:-1]] + 1
            elif beside:
                depth = beside[-1]
            else:
                depth = max(depth, len(number) - 1)
        if number:
            known.pop(number, None)
            known[number] = depth
        levels = [level for level in levels if level.depth < depth]
        chapter_depth = max(depth - len(number) + 1, 0) if number else depth
        levels.append(_Level(left, depth, chapter_depth))
        depths.append(depth)
    return depths


def section_number(text: str) -> tuple[str, ...] | None:
    match = _SECTION.match(text) or _CHAPTER.match(text)
    return tuple(match[1].split(".")) if match else None


def _height(box: list[float]) -> float:
    return box[3] - box[1]


def _read_row(lines: list[dict]) -> ContentsRow:
    text = ""
    boxes = []
    for line in lines:
        if text and not text[-1].isspace():
            text += " "
            boxes.append(None)
        for char in line["chars"]:
            # A ligature is one character with one frame and several letters.
            text += char["char"]
            boxes += [char["bbox"]] * len(char["char"])
    row = ContentsRow(
        text="",
        left=0.0,
        top=min(line["bbox"][1] for line in lines),
        bottom=max(line["bbox"][3] for line in lines),
        right=0.0,
        first_word_width=0.0,
    )

    end = len(text)
    match = PAGE_END.search(text)
    if match:
        end = match.start()
        gap = match["gap"]
        # A lone dot closes an abbreviation.
        if gap.startswith(".") and not gap[1:].strip():
            end += 1
        row.page = match["page"]
        row.led = _LEADER.match(gap) is not None
        row.page_right = max(
            box[2] for box in boxes[match.start("page") : match.end("page")]
        )
    else:
        leader = _LEADER_END.search(text)
        if leader:
            end = leader.start()
            row.closed = True

    printed = [i for i in range(end) if text[i].strip()]
    title = _clean(text[:end])
    row.opens = section_number(title) is not None or bool(_BULLET.match(title))
    title = _BULLET.sub("", title)
    row.text = " ".join(part for part in (title, row.page) if part)
    row.closed |= row.page is not None
    if printed:
        row.left = min(box[0] for box in (boxes[i] for i in printed))
        row.right = max(box[2] for box in (boxes[i] for i in printed))
        row.first_word_width = _first_word_width(text, boxes, printed[0])
    return row


def _clean(text: str) -> str:
    text = text.rstrip()
    if text.endswith(_LAYER_HYPHEN):
        text = text.rstrip(_LAYER_HYPHEN).rstrip("-") + "-"
    return " ".join(_LEADER.sub(" ", text).split())


def _first_word_width(text: str, boxes: list, start: int) -> float:
    end = start + 1
    # A script without spaces breaks at any character.
    while text[start] < chr(0x2E80) and end < len(text) and text[end].strip():
        end += 1
    return boxes[end - 1][2] - boxes[start][0]


def _fit_page_column(rows: list[ContentsRow], height: float) -> None:
    """Take the pages from the page column, where the contents has one.

    A number left of the column belongs to its title unless a leader leads to
    it. A number in the column is
    a page even when the title runs into it without a space.
    """
    edges = [row.page_right for row in rows if row.page]
    if len(edges) < 3:
        return
    column = float(np.median(edges))
    left = column - PAGE_EDGE_TOLERANCE * height
    if 2 * sum(edge >= left for edge in edges) <= len(edges):
        return
    for row in rows:
        glued = None if row.closed else _GLUED_PAGE.match(row.text)
        inner = row.page and row.page != row.text and not row.led
        if inner and row.page_right < left:
            row.right = max(row.right, row.page_right)
            row.page = None
            row.closed = False
        elif glued and abs(row.right - column) <= _GLUED_EDGE_TOLERANCE * height:
            row.text = f"{glued[1]} {glued[2]}"
            row.page = glued[2]
            row.page_right = row.right
            row.closed = True


def _join_lone_pages(rows: list[ContentsRow]) -> list[ContentsRow]:
    """The rows with each page that stands alone moved to the title above it."""
    out: list[ContentsRow] = []
    for row in rows:
        if out and out[-1].page is None and row.page == row.text:
            out[-1].text += f" {row.page}"
            out[-1].page = row.page
            out[-1].closed = True
        else:
            out.append(row)
    return out


def _is_hanging(rows: list[ContentsRow], idx: int, tolerance: float) -> bool:
    """True when the indent of the row holds only continuations.

    Each row at this indent follows a row without a page, has no section number,
    and leads to a page. One entry after a page makes the indent a level.
    """
    left = rows[idx].left
    if left <= min(row.left for row in rows) + tolerance:
        return False
    at_indent = [i for i, row in enumerate(rows) if abs(row.left - left) <= tolerance]
    return all(
        i > 0
        and not rows[i - 1].closed
        and not rows[i].opens
        and (rows[i].page is not None or i + 1 in at_indent)
        for i in at_indent
    )


def _wraps(rows: list[ContentsRow], idx: int, left: float, widest_gap: float) -> bool:
    """True when the first word of the row had no room at the end of the last one.

    A row set apart by more than `widest_gap` opens an entry. A contents without pages wraps nowhere: its short rows are all entries.
    """
    row, above = rows[idx], rows[idx - 1]
    if row.top - above.bottom > widest_gap:
        return False
    if row.left < left or 4 * sum(r.page is not None for r in rows) < len(rows):
        return False
    start = min(r.left for r in rows)
    width = max(max(r.right, r.page_right) for r in rows) - start
    room = max(r.right for r in rows) - above.right
    return (
        above.right >= start + _WRAP_MIN_WIDTH * width and row.first_word_width > room
    )
