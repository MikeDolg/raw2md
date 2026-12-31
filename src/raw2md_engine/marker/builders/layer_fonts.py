"""Compares each font of a text layer with a reading of its lines.

A PDF font can map its glyphs to wrong characters: the page looks right, and
the layer holds garbage. The recognition model reads a few lines of each font,
and the letters and digits of the reading are compared with the layer. The
module holds the choice of the lines and the verdict; the caller reads them.

A symbol font has no line of its own: its letters stand inside the lines of
other fonts. Such a font is judged by these letters alone, and the verdict
names a font, not a page: the other letters of the line are right.

The layer of a scan page comes from another OCR program, and its errors do
not follow the fonts. Such a page is judged alone, by a few of its lines.
"""

import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from difflib import SequenceMatcher
from itertools import zip_longest
from statistics import median_high
from typing import TypeVar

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
# The number of lines that give the verdict on a font or on a scan page.
SCORED_LINES = 3
# An empty reading takes another line, up to this many lines for a verdict.
MAX_READS = 9
# A sound font of a digital PDF scores 1.0 (165 fonts) and a broken one at most
# 0.45. A font of a scan layer, which holds OCR errors, falls as low as 0.65.
BROKEN_BELOW = 0.6
# The layer of a readable scan page scored 0.89 or more, and a layer with
# errors in most words 0.78 at most.
MISRECOGNIZED_BELOW = 0.8
# The letters and digits of a line that can judge a scan page when the page
# has no longer line, such as a title page or a drawing with a caption.
MIN_CHARACTERS = 4
# Blocks whose lines no reading judges, but whose text the output shows.
TABLE_BLOCKS = (BlockTypes.Table, BlockTypes.Form, BlockTypes.TableOfContents)
# A font without a usable line is judged by the letters of this many lines.
MIXED_LINES_PER_FONT = 5
# The share of its letters that the readings hold. The fonts with wrong letters
# scored 0.0 to 0.43. A sound font fell to 0.5 at most: a reading puts an index
# or a fraction in another order than the layer.
MISREAD_BELOW = 0.5
# Blocks whose layer text the output does not take: a page header, a footer,
# and a formula, which the recognition model reads anyway.
UNUSED_BLOCKS = (BlockTypes.PageHeader, BlockTypes.PageFooter, BlockTypes.Equation)

Key = TypeVar("Key", str, int)

_WORD = re.compile(r"[^\W\d_]{3,}")
_LATEX_COMMAND = re.compile(r"\\([A-Za-z]+)")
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
    """A layer line in one font; `bbox` is in the units of the page.

    `font` is empty when the line judges its page and not a font.
    """

    page_id: int
    font: str
    text: str
    bbox: tuple[float, float, float, float]


@dataclass(frozen=True)
class MixedLine(LayerLine):
    """A layer line that holds letters of `font` among the text of other fonts.

    `spans` gives the font and the text of each part of the line.
    """

    spans: tuple[tuple[str, str], ...]

    @property
    def letters(self) -> int:
        return sum(
            char.isalpha()
            for font, text in self.spans
            if font == self.font
            for char in text
        )


def usable_lines(
    page: PageGroup, provider_lines: list[ProviderOutput]
) -> list[LayerLine]:
    """The lines of a page that a reading can judge.

    A sound layer can hold text that the page does not show. It mostly lies
    under a picture or across the visible lines, so a line inside a picture is
    out, and so is a line that another line covers in part.
    """
    usable = []
    for provider_line in _readable_lines(page, provider_lines, REREAD_EXCLUDED_BLOCKS):
        fonts = {span.font for span in provider_line.spans if span.text.strip()}
        text = _line_text(provider_line)
        if len(fonts) == 1 and _has_words(text):
            usable.append(
                LayerLine(
                    page.page_id,
                    fonts.pop(),
                    text,
                    tuple(provider_line.line.polygon.bbox),
                )
            )
    return usable


def scan_page_lines(
    page: PageGroup, provider_lines: list[ProviderOutput]
) -> list[LayerLine]:
    """The lines that judge the layer of a scan page, in the order of reading.

    The lines with enough letters in words go first, and the short lines stand
    in for them. The overlong and the covered lines go last: a page of drawings
    can have no other line than a long caption. Each group is spread over the
    page. A line of a formula gives no verdict: its reading in LaTeX does not
    follow the order of the layer.
    """
    wordy, short, spare = [], [], []
    for provider_line, is_clear in _level_lines(
        page, provider_lines, (*REREAD_EXCLUDED_BLOCKS, BlockTypes.Equation)
    ):
        text = _line_text(provider_line)
        if sum(char.isalnum() for char in text) < MIN_CHARACTERS:
            continue
        line = LayerLine(page.page_id, "", text, tuple(provider_line.line.polygon.bbox))
        if not is_clear:
            _add_spare(spare, line)
        elif _has_words(text):
            wordy.append(line)
        else:
            short.append(line)
    return [
        lines[index]
        for lines in (wordy, short, spare)
        for index in spread_order(len(lines))
    ]


def mixed_lines(
    page: PageGroup, provider_lines: list[ProviderOutput], fonts: set[str]
) -> list[MixedLine]:
    """The lines of a page that hold letters of these fonts, one for each font."""
    mixed = []
    for provider_line in _readable_lines(
        page, provider_lines, REREAD_EXCLUDED_BLOCKS + UNUSED_BLOCKS
    ):
        spans = tuple((span.font, span.text) for span in provider_line.spans)
        mixed.extend(
            MixedLine(
                page.page_id,
                font,
                _line_text(provider_line),
                tuple(provider_line.line.polygon.bbox),
                spans,
            )
            for font in sorted(_letter_fonts(provider_line) & fonts)
        )
    return mixed


def fonts_of_output(page: PageGroup, provider_lines: list[ProviderOutput]) -> set[str]:
    """The fonts of the letters that the output takes from the layer of a page."""
    unused = unused_boxes(page)
    return {
        font
        for provider_line in provider_lines
        if not bbox_center_in_blocks(provider_line.line.polygon.bbox, unused)
        for font in _letter_fonts(provider_line)
    }


def unused_boxes(page: PageGroup) -> list[list[float]]:
    """The boxes of the blocks whose layer text the output does not take."""
    return _boxes_of(page, (BlockTypes.Picture, BlockTypes.Figure, *UNUSED_BLOCKS))


def _boxes_of(
    page: PageGroup, block_types: tuple[BlockTypes, ...]
) -> list[list[float]]:
    blocks = map(page.get_block, page.structure or [])
    return [block.polygon.bbox for block in blocks if block.block_type in block_types]


def _line_text(provider_line: ProviderOutput) -> str:
    return "".join(span.text for span in provider_line.spans).strip()


def _add_spare(spare: list[LayerLine], line: LayerLine) -> None:
    """Add a line, unless the list holds a copy of it: one visible line has one vote.

    Of two copies the smaller box stays: the larger one takes in other print.
    """
    for index, other in enumerate(spare):
        if normalize(line.text) == normalize(other.text) and (
            bbox_center_in_blocks(line.bbox, [list(other.bbox)])
            or bbox_center_in_blocks(other.bbox, [list(line.bbox)])
        ):
            if _area(line.bbox) < _area(other.bbox):
                spare[index] = line
            return
    spare.append(line)


def _area(bbox: tuple[float, float, float, float]) -> float:
    return (bbox[2] - bbox[0]) * (bbox[3] - bbox[1])


def _has_words(text: str) -> bool:
    return sum(map(len, _WORD.findall(text))) >= MIN_LETTERS


def _letter_fonts(provider_line: ProviderOutput) -> set[str]:
    return {
        span.font
        for span in provider_line.spans
        if any(char.isalpha() for char in span.text)
    }


def _readable_lines(
    page: PageGroup,
    provider_lines: list[ProviderOutput],
    excluded_blocks: tuple[BlockTypes, ...],
) -> list[ProviderOutput]:
    return [
        provider_line
        for provider_line, is_clear in _level_lines(
            page, provider_lines, excluded_blocks
        )
        if is_clear
    ]


def _level_lines(
    page: PageGroup,
    provider_lines: list[ProviderOutput],
    excluded_blocks: tuple[BlockTypes, ...],
) -> list[tuple[ProviderOutput, bool]]:
    """The horizontal lines outside the excluded blocks.

    The flag tells a line of a usual length that no other line covers.
    """
    excluded = _boxes_of(page, excluded_blocks)
    boxes = [provider_line.line.polygon.bbox for provider_line in provider_lines]
    return [
        (
            provider_line,
            len(_line_text(provider_line)) <= MAX_LENGTH
            and not _is_covered(index, boxes),
        )
        for index, provider_line in enumerate(provider_lines)
        if provider_line.line.polygon.width
        > MIN_ASPECT * provider_line.line.polygon.height
        and not bbox_center_in_blocks(boxes[index], excluded)
    ]


def fonts_in_tables(page: PageGroup, provider_lines: list[ProviderOutput]) -> set[str]:
    """The fonts of the letters and digits in the tables of a page.

    A line of a table is not compared, because a cell is short and its reading
    can take in a neighbor. The verdict on its font comes from other lines.
    """
    tables = _boxes_of(page, TABLE_BLOCKS)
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
    return _by_turns(
        lines, lambda page: [page[index] for index in spread_order(len(page))]
    )


def _by_turns(
    lines: Iterable[LayerLine],
    order_in_page: Callable[[list[LayerLine]], list[LayerLine]],
) -> list[LayerLine]:
    by_page: dict[int, list[LayerLine]] = defaultdict(list)
    for line in lines:
        by_page[line.page_id].append(line)
    pages = [order_in_page(by_page[page_id]) for page_id in sorted(by_page)]
    spread = [pages[index] for index in spread_order(len(pages))]
    return [line for turn in zip_longest(*spread) for line in turn if line is not None]


def _greek_letter(command: re.Match[str]) -> str:
    """The Greek letter that a LaTeX command names, or nothing."""
    name = command.group(1).lower().removeprefix("var")
    # Unicode spells this one name without the `b`.
    name = "lamda" if name == "lambda" else name
    try:
        return unicodedata.lookup(f"GREEK SMALL LETTER {name}")
    except KeyError:
        return ""


def normalize(text: str) -> str:
    """The letters and digits of a text, without case, accents, and markup."""
    text = unicodedata.normalize("NFKD", text)
    text = _LATEX_COMMAND.sub(_greek_letter, text).lower()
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
    """The similarities of the lines read for each font."""
    by_font: dict[str, list[LayerLine]] = defaultdict(list)
    for line in lines:
        by_font[line.font].append(line)
    return score_lines(
        {font: sample_order(font_lines) for font, font_lines in by_font.items()}, read
    )


def score_lines(
    lines: Mapping[Key, list[LayerLine]],
    read: Callable[[list[LayerLine]], list[str]],
) -> dict[Key, list[float]]:
    """The similarities of the first lines of each font or page.

    `read` returns one reading for each line. An empty reading says nothing
    about the layer, so the next line takes its place.
    """
    queues = {key: queue[:MAX_READS] for key, queue in lines.items()}
    scores: dict[Key, list[float]] = {key: [] for key in queues}
    while True:
        batch = []
        for key, queue in queues.items():
            missing = SCORED_LINES - len(scores[key])
            batch.extend((key, line) for line in queue[:missing])
            del queue[:missing]
        if not batch:
            return scores
        readings = read([line for _, line in batch])
        for (key, line), reading in zip(batch, readings, strict=True):
            score = similarity(line.text, reading)
            if score is not None:
                scores[key].append(score)


def is_broken(scores: list[float]) -> bool:
    """Whether the median similarity of a font is too low.

    Of two middle values the higher one counts, so one bad reading of two does
    not reject a font. A font without a score passes.
    """
    return bool(scores) and median_high(scores) < BROKEN_BELOW


def is_misrecognized(scores: list[float]) -> bool:
    """Whether the layer of a scan page is too far from the readings.

    A page without a score fails: nothing shows that its layer is right.
    """
    return not scores or median_high(scores) < MISRECOGNIZED_BELOW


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


def misread_fonts(
    lines: Iterable[MixedLine], read: Callable[[list[LayerLine]], list[str]]
) -> set[str]:
    """The fonts whose own letters are not in the readings of their lines.

    The lines with the most letters of a font go first, spread over its pages.
    An empty reading does not count. A line with letters of two fonts is read
    once.
    """
    by_font: dict[str, list[MixedLine]] = defaultdict(list)
    for line in lines:
        by_font[line.font].append(line)
    chosen = [
        line
        for font_lines in by_font.values()
        for line in _by_turns(
            font_lines, lambda page: sorted(page, key=lambda one: -one.letters)
        )[:MIXED_LINES_PER_FONT]
    ]
    places = {(line.page_id, line.bbox): line for line in chosen}
    if not places:
        return set()
    readings = dict(zip(places, read(list(places.values())), strict=True))

    found: Counter[str] = Counter()
    total: Counter[str] = Counter()
    for line in chosen:
        reading = normalize(strip_table_tags(readings[line.page_id, line.bbox]))
        if reading:
            matches = _own_letter_matches(line, reading)
            found[line.font] += sum(matches)
            total[line.font] += len(matches)
    return {
        font for font, count in total.items() if found[font] < MISREAD_BELOW * count
    }


def _own_letter_matches(line: MixedLine, reading: str) -> list[bool]:
    """For each letter of the font of the line, whether the reading holds it."""
    layer = ""
    own = []
    for font, text in line.spans:
        chars = normalize(text)
        own.extend(font == line.font and char.isalpha() for char in chars)
        layer += chars
    blocks = SequenceMatcher(None, layer, reading, autojunk=False).get_matching_blocks()
    matched = {
        index for block in blocks for index in range(block.a, block.a + block.size)
    }
    return [index in matched for index, is_own in enumerate(own) if is_own]
