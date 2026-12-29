"""The printed rows of a contents without a text layer, and its read entries.

The recognition model reads a contents in bands of whole rows and gives each
entry as a line of its own. The image gives what the read does not hold: the
left edge of each entry, and how much text the band prints. The module needs
no model.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

import cv2
import numpy as np

from raw2md_engine.marker.utils.contents import (
    INDENT_TOLERANCE,
    PAGE_EDGE_TOLERANCE,
    PAGE_END,
    group_rows,
)
from raw2md_engine.marker.utils.image import DARK_FILL, stroke_mask

# A longer band reaches the token limit of the model.
MAX_BAND_ROWS = 24
# A read with less text per printed width lost a part of the band, as a loop on
# a dot leader does. Lossy reads measured 0.0-0.3, sound ones 1.2 and more.
MIN_READ_DENSITY = 0.6
# The least ink, in row heights, that shows a loss. Beside a few words, a stamp
# outweighs the text: such bands measured up to 9, and the lossy ones over 100.
MIN_JUDGED_INK = 12

# White pixels around the frame of the detector.
_ROW_PAD = 2
# A rule is a straight stroke of at least this many row heights.
_RULE_HEIGHTS = 3
# The dots of a leader are lower than this share of the row.
_GLYPH_MIN_HEIGHT = 0.3
# A heading stands in the middle when its margins differ by less than this
# share of the contents width and each is wider than a quarter of it.
_CENTER_SHIFT = 0.1
# A frame of the detector above this many row heights can hold several rows.
_TALL_BOX = 1.5
# Between two rows of a slanted scan the ink falls below this share of the peak.
_GAP_INK = 0.1
# Left of the frame of the detector stands text that the detector missed, or a
# picture and scan dirt. Text is at least this wide in row heights, and none of
# its pieces is taller than this.
_MISSED_MIN_WIDTH = 0.25
_MISSED_MAX_HEIGHT = 2
# A row that the detector missed has at least this many row heights of glyphs.
_ROW_MIN_WIDTH = 2

# The first sign of the scripts whose characters are twice as wide.
_WIDE = chr(0x2E80)
# `>` before a number is a sign of comparison.
_MARK = re.compile(r"^(?:(?:[•▪◦‣●○■□➢➤]|[-*](?=\s)|>(?=\s+[^\d\s]))\s*)+")
# The model shortens a leader to three dots.
_READ_LEADER = re.compile(r"\s*(?:\.\s*){3,}|\s*(?:[·•…⋯_]\s*){2,}")
# The leader and the tags of a read take no part in the width of its text.
_NO_WIDTH = re.compile(r"<[^<>]{1,30}>|[\s.·…⋯]+")
_LIST_LETTER = re.compile(r"^\w{1,4}[.)]")

# The match of entries with rows adds up the logarithm of the width ratio of
# each entry and these costs.
_SKIP_ROW = 0.7
_NO_ROW = 1.5
_WRONG_PAGE_SIDE = 0.5
_MAX_ENTRY_ROWS = 8


@dataclass
class ScanRow:
    """One printed row: its height range, and the ink of its glyphs.

    `width` leaves out the leader and the gaps.
    """

    top: float
    bottom: float
    left: float
    right: float
    width: float


@dataclass
class ScanBand:
    """Rows that the model reads as one image, and the read.

    `parts` holds the halves of a band whose read was cut or short.
    """

    rows: list[ScanRow]
    top: float
    bottom: float
    text: str = ""
    cut: bool = False
    parts: list[ScanBand] = field(default_factory=list)


def has_ink(image: np.ndarray) -> bool:
    return bool(_strokes(image).any())


def scan_rows(image: np.ndarray, boxes: list[list[float]]) -> list[ScanRow]:
    """The printed rows, top to bottom, from the frames of the text detector.

    A row that the detector missed comes from the ink between the others.
    """
    if not boxes:
        return []
    height = float(np.median([box[3] - box[1] for box in boxes]))
    ink = _without_rules(_strokes(image), height)
    boxes = [piece for box in boxes for piece in _single_rows(ink, box, height)]
    rows = group_rows([{"bbox": box} for box in boxes])
    frames = []
    for row in rows:
        left = min(line["bbox"][0] for line in row)
        top = min(line["bbox"][1] for line in row) - _ROW_PAD
        bottom = max(line["bbox"][3] for line in row) + _ROW_PAD
        frames.append((max(top, 0), min(bottom, image.shape[0]), left))
    found = [_read_ink(ink, top, bottom) for top, bottom, _ in frames]
    small = _without_tall(ink, _MISSED_MAX_HEIGHT * height)
    for row, (top, bottom, left) in zip(found, frames, strict=True):
        start = left - height
        if row.left < start:
            missed = _read_ink(small[:, : int(start)], top, bottom)
            if missed.width >= _MISSED_MIN_WIDTH * height:
                row.left = missed.left
            else:
                row.left = _read_ink(ink, top, bottom, start).left
    found += [
        row
        for top, bottom in _missed_frames(small, frames, height)
        if (row := _read_ink(small, top, bottom)).width >= _ROW_MIN_WIDTH * height
    ]
    return sorted(found, key=lambda row: row.top + row.bottom)


def row_height(rows: list[ScanRow]) -> float:
    return float(np.median([row.bottom - row.top for row in rows])) if rows else 0.0


def text_bands(rows: list[ScanRow], height: float) -> list[ScanBand]:
    """Bands of at most `MAX_BAND_ROWS` rows that cover the whole image."""
    band = ScanBand(rows, 0, height)
    bands = []
    while len(band.rows) > MAX_BAND_ROWS:
        first, band = _cut(band, MAX_BAND_ROWS * 2 // 3, MAX_BAND_ROWS)
        bands.append(first)
    return [*bands, band]


def halve(band: ScanBand) -> list[ScanBand]:
    """The two halves of a band, or nothing for a band of one row."""
    count = len(band.rows)
    if count < 2:
        return []
    return list(_cut(band, max(count // 3, 1), max(count * 2 // 3, 1)))


def is_short(band: ScanBand) -> bool:
    """True when the read holds much less text than the band prints."""
    printed = _printed_width(band)
    if printed < MIN_JUDGED_INK:
        return False
    return text_units(band.text) < MIN_READ_DENSITY * printed


def settled(band: ScanBand) -> list[ScanBand]:
    """The bands whose reads give the text: the band itself, or its parts.

    A short read stands when its parts hold no more text than it does. A cut
    read gives way to parts that are richer than it, or that are not short: a
    loop makes a cut read long.
    """
    if not band.parts:
        return [band]
    parts = [leaf for part in band.parts for leaf in settled(part)]
    units = sum(text_units(part.text) for part in parts)
    own = text_units(band.text)
    if band.cut:
        sound = max(MIN_READ_DENSITY * _printed_width(band), 1)
        return parts if units > own or units >= sound else [band]
    return parts if units > own else [band]


def text_units(text: str) -> int:
    """The printed width of the text in narrow characters, without the leaders."""
    return sum(2 if char >= _WIDE else 1 for char in _NO_WIDTH.sub("", text))


def clean_entry(text: str) -> str:
    """The text of a read entry without its list mark and its leader."""
    text = _MARK.sub("", text.strip())
    match = PAGE_END.search(text)
    if match is None:
        return " ".join(_READ_LEADER.sub(" ", text).split())
    end = match.start()
    # A lone dot closes an abbreviation.
    if match["gap"].startswith(".") and not match["gap"][1:].strip():
        end += 1
    title = _READ_LEADER.sub(" ", text[:end])
    return " ".join([*title.split(), match["page"]])


def entry_lefts(texts: list[str], rows: list[ScanRow]) -> list[float | None]:
    """The left edge of each entry of one band: that of its first row.

    Consecutive rows share the entries by their widths. An entry that ends on a
    page ends on a row that reaches the page column. A row that no entry holds,
    and an entry without a row, both cost.
    """
    if not texts or not rows:
        return [None] * len(texts)
    lengths = [max(text_units(text), 1) for text in texts]
    widths = [max(row.width, 1.0) for row in rows]
    scale = sum(widths) / sum(lengths)
    mean = sum(widths) / len(widths)
    column = float(np.percentile([row.right for row in rows], 75))
    column -= PAGE_EDGE_TOLERANCE * row_height(rows)
    has_page = [PAGE_END.search(text) is not None for text in texts]
    total = np.concatenate([[0.0], np.cumsum(widths)])

    count, size = len(texts), len(rows)
    costs = np.full((count + 1, size + 1), math.inf)
    costs[0, 0] = 0.0
    # The number of rows that the entry holds; None when the row is skipped.
    steps: list[list[int | None]] = [[None] * (size + 1) for _ in range(count + 1)]
    for entry in range(count + 1):
        for end in range(size + 1):
            if end:
                skip = costs[entry, end - 1]
                skip += _SKIP_ROW * min(widths[end - 1] / mean, 1)
                if skip < costs[entry, end]:
                    costs[entry, end], steps[entry][end] = skip, None
            if not entry:
                continue
            if costs[entry - 1, end] + _NO_ROW < costs[entry, end]:
                costs[entry, end] = costs[entry - 1, end] + _NO_ROW
                steps[entry][end] = 0
            for taken in range(1, min(end, _MAX_ENTRY_ROWS) + 1):
                width = total[end] - total[end - taken]
                cost = abs(math.log(width / (lengths[entry - 1] * scale)))
                if has_page[entry - 1] != (rows[end - 1].right >= column):
                    cost += _WRONG_PAGE_SIDE
                cost += costs[entry - 1, end - taken]
                if cost < costs[entry, end]:
                    costs[entry, end], steps[entry][end] = cost, taken

    lefts: list[float | None] = [None] * count
    entry, end = count, size
    while entry:
        taken = steps[entry][end]
        if taken is None:
            end -= 1
            continue
        end -= taken
        entry -= 1
        if taken:
            lefts[entry] = rows[end].left
    return lefts


def level_edges(rows: list[ScanRow]) -> list[ScanRow]:
    """The rows with each centred heading moved to the margin.

    A heading in the middle of the contents stands above the entries at the
    margin, and its edge gives no indent.
    """
    if not rows:
        return []
    start = min(row.left for row in rows)
    width = max(row.right for row in rows) - start
    out = []
    for row in rows:
        before = row.left - start
        after = start + width - row.right
        centred = min(before, after) > width / 4
        if centred and abs(before - after) < _CENTER_SHIFT * width:
            row = ScanRow(row.top, row.bottom, start, row.right, row.width)
        out.append(row)
    return out


def join_entries(
    entries: list[tuple[str, float | None]],
) -> list[tuple[list[str], float]]:
    """The entries with each title whose rows the read left apart in one entry.

    The next row goes on with a small letter or after a comma. Only a contents that gives a page
    to most of its entries shows that a title is open. An entry without an edge
    takes that of the entry above it.
    """
    closed = [PAGE_END.search(text) is not None for text, _ in entries]
    paged = 2 * sum(closed) > len(entries)
    out: list[tuple[list[str], float]] = []
    for idx, (text, left) in enumerate(entries):
        goes_on = (
            idx > 0
            and paged
            and not closed[idx - 1]
            and not _LIST_LETTER.match(text)
            and (text[0].islower() or entries[idx - 1][0].endswith(","))
        )
        if goes_on:
            out[-1][0].append(text)
        elif left is None:
            out.append(([text], out[-1][1] if out else 0.0))
        else:
            out.append(([text], left))
    return out


def _printed_width(band: ScanBand) -> float:
    """The width of the glyphs of the band, in row heights."""
    return sum(row.width / (row.bottom - row.top) for row in band.rows)


def _strokes(image: np.ndarray) -> np.ndarray:
    """The ink of the image, also of light print on a dark fill."""
    return stroke_mask(255 - image if image.mean() < DARK_FILL else image) > 0


def _cut(band: ScanBand, low: int, high: int) -> tuple[ScanBand, ScanBand]:
    """The band in two, at the widest gap after `low` to `high` rows."""
    rows = band.rows
    high = min(high, len(rows) - 1)
    at = max(range(low, high + 1), key=lambda i: rows[i].top - rows[i - 1].bottom)
    y = (rows[at].top + rows[at - 1].bottom) / 2
    return (
        ScanBand(rows[:at], band.top, y),
        ScanBand(rows[at:], y, band.bottom),
    )


def _without_rules(ink: np.ndarray, height: float) -> np.ndarray:
    """The ink without the underlines and the frames."""
    strokes = ink.astype(np.uint8)
    size = max(int(_RULE_HEIGHTS * height), 2)
    border = {"borderType": cv2.BORDER_CONSTANT, "borderValue": 0}
    rules = np.zeros_like(strokes)
    for shape in ((1, size), (size, 1)):
        line = np.ones(shape, np.uint8)
        rules |= cv2.morphologyEx(strokes, cv2.MORPH_OPEN, line, **border)
    return ink & (cv2.dilate(rules, np.ones((3, 3), np.uint8)) == 0)


def _without_tall(ink: np.ndarray, height: float) -> np.ndarray:
    """The ink without the connected pieces above `height`."""
    count, labels, stats, _ = cv2.connectedComponentsWithStats(ink.astype(np.uint8))
    keep = stats[:, cv2.CC_STAT_HEIGHT] <= height
    keep[0] = False
    return keep[labels] if count > 1 else ink


def _single_rows(ink: np.ndarray, box: list[float], height: float) -> list[list[float]]:
    """The box, or its rows when it is tall and nearly white lines part its ink."""
    x0, y0, x1, y1 = (max(int(edge), 0) for edge in box)
    if y1 - y0 <= _TALL_BOX * height:
        return [box]
    profile = ink[y0:y1, x0:x1].sum(axis=1)
    rows = [
        [box[0], y0 + top, box[2], y0 + bottom]
        for top, bottom in _runs(profile > _GAP_INK * profile.max(initial=0))
        if bottom - top >= 0.5 * height
    ]
    return rows if len(rows) > 1 else [box]


def _missed_frames(
    ink: np.ndarray, frames: list[tuple[float, float, float]], height: float
) -> list[tuple[float, float]]:
    """The height ranges of the ink between the frames that can hold a row."""
    free = ink.any(axis=1)
    for top, bottom, _ in frames:
        free[int(top) : math.ceil(bottom)] = False
    return [
        (max(top - _ROW_PAD, 0), min(bottom + _ROW_PAD, len(free)))
        for top, bottom in _runs(free)
        if 0.5 * height <= bottom - top <= 1.5 * height
    ]


def _runs(on: np.ndarray) -> list[tuple[int, int]]:
    """The (start, end) indices of each run of true values."""
    edges = np.flatnonzero(np.diff(np.concatenate([[0], on.astype(np.int8), [0]])))
    return [(int(a), int(b)) for a, b in zip(edges[::2], edges[1::2], strict=True)]


def _read_ink(ink: np.ndarray, top: float, bottom: float, start: float = 0) -> ScanRow:
    """The row between two heights, from the ink right of `start`."""
    y0, y1, x0 = int(top), math.ceil(bottom), max(int(start), 0)
    part = ink[y0:y1, x0:]
    glyphs = []
    for a, b in _runs(part.any(axis=0)):
        lines = np.flatnonzero(part[:, a:b].any(axis=1))
        if lines[-1] - lines[0] + 1 >= _GLYPH_MIN_HEIGHT * (y1 - y0):
            glyphs.append((a + x0, b + x0))
    if not glyphs:
        return ScanRow(top, bottom, max(start, 0), max(start, 0), 0.0)
    width = sum(b - a for a, b in glyphs)
    return ScanRow(top, bottom, glyphs[0][0], glyphs[-1][1], float(width))
