"""Compares each font of a text layer with a reading of its lines.

A PDF font can map its glyphs to wrong characters: the page looks right, and
the layer holds garbage. The recognition model reads a few lines of each font,
and the letters and digits of the reading are compared with the layer. The
module holds the choice of the lines and the verdict; the caller reads them.

A font without a usable line, such as a symbol font, is not checked, and
nothing here tells that its characters are wrong.
"""

import re
import unicodedata
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from difflib import SequenceMatcher
from itertools import zip_longest
from statistics import median_high

from raw2md_engine.marker.builders.ocr import (
    REREAD_EXCLUDED_BLOCKS,
    bbox_center_in_blocks,
)
from raw2md_engine.marker.providers import ProviderOutput
from raw2md_engine.marker.schema import BlockTypes
from raw2md_engine.marker.schema.groups.page import PageGroup
from raw2md_engine.surya.recognition.xiaomi import strip_table_tags

# Only runs of three letters or more count: a line of formula symbols holds
# many letters, and its reading in LaTeX does not follow their order.
MIN_LETTERS = 15
MAX_LENGTH = 110
# The width of a line over its height; a vertical line falls below it.
MIN_ASPECT = 2.0
# The largest share of a line that another line of the page may cover.
MAX_COVERED = 0.1
LINES_PER_FONT = 3
# An empty reading takes another line of the font, up to this many lines.
MAX_READS_PER_FONT = 9
# A sound font of a digital PDF scores 1.0 (165 fonts) and a broken one at most
# 0.45. A font of a scan layer, which holds OCR errors, falls as low as 0.65.
BROKEN_BELOW = 0.6
# Enough for the reading of a line of the largest length.
READ_TOKENS = 128
# Blocks whose lines no reading judges, but whose text the output shows.
TABLE_BLOCKS = (BlockTypes.Table, BlockTypes.Form, BlockTypes.TableOfContents)

_WORD = re.compile(r"[^\W\d_]{3,}")
_LATEX_COMMAND = re.compile(r"\\[A-Za-z]+")
# Lowercase Cyrillic letters that print as a Latin letter. A layer and a
# reading may each pick either of the two.
LATIN_LOOKALIKES = {
    0x0430: "a",
    0x0432: "b",
    0x0435: "e",
    0x043A: "k",
    0x043C: "m",
    0x043D: "h",
    0x043E: "o",
    0x0440: "p",
    0x0441: "c",
    0x0442: "t",
    0x0443: "y",
    0x0445: "x",
    0x0456: "i",
    0x0458: "j",
}


@dataclass(frozen=True)
class LayerLine:
    """A layer line in one font; `bbox` is in the units of the page."""

    page_id: int
    font: str
    text: str
    bbox: tuple[float, float, float, float]


def usable_lines(
    page: PageGroup, provider_lines: list[ProviderOutput]
) -> list[LayerLine]:
    """The lines of a page that a reading can judge.

    A sound layer can hold text that the page does not show. It mostly lies
    under a picture or across the visible lines, so a line inside a picture is
    out, and so is a line that another line covers in part.
    """
    blocks = [page.get_block(block_id) for block_id in page.structure or []]
    excluded = [
        block.polygon.bbox
        for block in blocks
        if block.block_type in REREAD_EXCLUDED_BLOCKS
    ]
    boxes = [provider_line.line.polygon.bbox for provider_line in provider_lines]
    usable = []
    for index, provider_line in enumerate(provider_lines):
        fonts = {span.font for span in provider_line.spans if span.text.strip()}
        text = "".join(span.text for span in provider_line.spans).strip()
        polygon = provider_line.line.polygon
        if (
            len(fonts) == 1
            and len(text) <= MAX_LENGTH
            and sum(map(len, _WORD.findall(text))) >= MIN_LETTERS
            and polygon.width > MIN_ASPECT * polygon.height
            and not bbox_center_in_blocks(polygon.bbox, excluded)
            and not _is_covered(index, boxes)
        ):
            usable.append(
                LayerLine(page.page_id, fonts.pop(), text, tuple(polygon.bbox))
            )
    return usable


def fonts_in_tables(page: PageGroup, provider_lines: list[ProviderOutput]) -> set[str]:
    """The fonts of the letters and digits in the tables of a page.

    A line of a table is not compared, because a cell is short and its reading
    can take in a neighbor. The verdict on its font comes from other lines.
    """
    tables = [
        block.polygon.bbox
        for block in map(page.get_block, page.structure or [])
        if block.block_type in TABLE_BLOCKS
    ]
    return {
        span.font
        for provider_line in provider_lines
        if bbox_center_in_blocks(provider_line.line.polygon.bbox, tables)
        for span in provider_line.spans
        if any(char.isalnum() for char in span.text)
    }


def _is_covered(index: int, boxes: list[list[float]]) -> bool:
    left, top, right, bottom = boxes[index]
    most = MAX_COVERED * (right - left) * (bottom - top)
    return any(
        max(0.0, min(right, box[2]) - max(left, box[0]))
        * max(0.0, min(bottom, box[3]) - max(top, box[1]))
        > most
        for other, box in enumerate(boxes)
        if other != index
    )


def spread_order(count: int) -> list[int]:
    """The indexes below `count`: the middle, then the centers of 3, 9, ... parts.

    The first three indexes stand evenly, and so does each longer start.
    """
    order: dict[int, None] = {}
    parts = 1
    while len(order) < count:
        for part in range(parts):
            order.setdefault((2 * part + 1) * count // (2 * parts))
        parts *= 3
    return list(order)


def sample_order(lines: Iterable[LayerLine]) -> list[LayerLine]:
    """The lines of a font in the order of reading, spread over its pages.

    Each page gives one line before any page gives a second one. The order
    depends on the lines alone, so a repeated run reads the same lines.
    """
    by_page: dict[int, list[LayerLine]] = defaultdict(list)
    for line in lines:
        by_page[line.page_id].append(line)
    pages = [by_page[page_id] for page_id in sorted(by_page)]
    spread = [
        [pages[page][line] for line in spread_order(len(pages[page]))]
        for page in spread_order(len(pages))
    ]
    return [line for turn in zip_longest(*spread) for line in turn if line is not None]


def normalize(text: str) -> str:
    """The letters and digits of a text, without case, accents, and markup."""
    text = _LATEX_COMMAND.sub("", unicodedata.normalize("NFKD", text)).lower()
    return "".join(char for char in text if char.isalnum()).translate(LATIN_LOOKALIKES)


def similarity(layer: str, reading: str) -> float | None:
    """The share of equal letters and digits; None when the reading holds none."""
    read = normalize(strip_table_tags(reading))
    if not read:
        return None
    return SequenceMatcher(None, normalize(layer), read, autojunk=False).ratio()


def score_fonts(
    lines: Iterable[LayerLine], read: Callable[[list[LayerLine]], list[str]]
) -> dict[str, list[float]]:
    """The similarities of the lines read for each font.

    `read` returns one reading for each line. An empty reading says nothing
    about the layer, so another line of the font takes its place.
    """
    by_font: dict[str, list[LayerLine]] = defaultdict(list)
    for line in lines:
        by_font[line.font].append(line)
    queues = {
        font: sample_order(font_lines)[:MAX_READS_PER_FONT]
        for font, font_lines in by_font.items()
    }
    scores: dict[str, list[float]] = {font: [] for font in queues}
    while True:
        batch = []
        for font, queue in queues.items():
            missing = LINES_PER_FONT - len(scores[font])
            batch.extend(queue[:missing])
            del queue[:missing]
        if not batch:
            return scores
        for line, reading in zip(batch, read(batch), strict=True):
            score = similarity(line.text, reading)
            if score is not None:
                scores[line.font].append(score)


def is_broken(scores: list[float]) -> bool:
    """Whether the median similarity of a font is too low.

    Of two middle values the higher one counts, so one bad reading of two does
    not reject a font. A font without a score passes.
    """
    return bool(scores) and median_high(scores) < BROKEN_BELOW


def broken_pages(
    lines: Iterable[LayerLine],
    scores: dict[str, list[float]],
    table_fonts: Mapping[int, set[str]],
) -> set[int]:
    """The pages that hold a usable line or a table in a broken font.

    `table_fonts` maps a page to the fonts of its tables.
    """
    broken = {font for font, values in scores.items() if is_broken(values)}
    return {line.page_id for line in lines if line.font in broken} | {
        page_id for page_id, fonts in table_fonts.items() if fonts & broken
    }
