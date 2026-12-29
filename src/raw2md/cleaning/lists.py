"""Rules that restore a converter's demoted, misnested, or split list markup.

`normalize_lists` and `separate_bold_list_marker` rewrite a block of adjacent
list-item lines. `drop_stray_bullet_glyph` and `promote_dingbat_bullet` read
one line at a time. `rejoin_split_list_items` reads an item against the line
above it. A block that could be genuine nesting stays untouched, and so does a
printed contents, whose nesting states the levels of the headings.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from itertools import pairwise

from raw2md.cleaning.contents_lists import contents_list_lines
from raw2md.cleaning.prose import demark_seam_end
from raw2md.cleaning.segments import (
    LIST_ITEM_RE,
    declares_a_symbol,
    display_block_lines,
    is_image_only_line,
)
from raw2md.mdtext.lines import ATX_HEADING_RE, is_thematic_break
from raw2md.mdtext.math_spans import is_math_only_line
from raw2md.mdtext.pages import page_mark_number
from raw2md.mdtext.seams import (
    caption_label_end,
    closes_sentence,
    first_half_runs_on,
    second_half_runs_on,
)
from raw2md.mdtext.tables import has_cell_separator
from raw2md.mdtext.zones import Segment

# A demoted ordered marker as bullet text. The number ends at whitespace, so
# a version string like `2.text` does not match.
_NUMBER_TEXT_RE = re.compile(r"^(\d{1,9})([.)])(?=\s|$)")

_BULLET_MARKERS = frozenset("-*+")

# A numbered marker demoted to bold (`**10.**`) and glued to the first word.
# Only at the start of the content, where a marker sits. Punctuation after it
# (`**10.**,`) is ordinary typography.
_BOLD_NUMBER_MARKER_RE = re.compile(r"^(\*\*\d{1,9}[.)]\*\*)(?=\w)")


@dataclass(frozen=True)
class _ListItem:
    """A parsed list-item line: its raw text and its marker parts."""

    raw: str
    indent: int
    marker: str
    gap: str
    content: str


def _parse_list_item(line: str) -> _ListItem | None:
    """Parse `line` as a list item, or None for a non-item or thematic break."""
    if is_thematic_break(line.strip()):
        return None
    m = LIST_ITEM_RE.match(line)
    if m is None:
        return None
    return _ListItem(
        raw=line,
        indent=len(m.group(1)),
        marker=m.group(2),
        gap=m.group(3),
        content=m.group(4),
    )


def _walk_item_blocks(
    seg_list: list[Segment], fix: Callable[[list[_ListItem], bool], list[str]]
) -> list[Segment]:
    """Group adjacent item lines into blocks and rewrite each with `fix`.

    A rule needs the block's base indent: a deep item is a nested child when a
    shallower item vouches for it, and indented code otherwise. `fix` also gets
    whether indented text continues the last item after blank lines: moving
    that item would turn the text into code. A block of a contents list stays.
    """
    in_contents = contents_list_lines(seg_list)
    out: list[Segment] = []
    idx = 0
    count = len(seg_list)
    while idx < count:
        line, protected = seg_list[idx]
        if protected or idx in in_contents or _parse_list_item(line) is None:
            out.append((line, protected))
            idx += 1
            continue
        block: list[_ListItem] = []
        while idx < count and not seg_list[idx][1] and idx not in in_contents:
            item = _parse_list_item(seg_list[idx][0])
            if item is None:
                break
            block.append(item)
            idx += 1
        open_tail = _indented_tail(seg_list, idx)
        out.extend((fixed, False) for fixed in fix(block, open_tail))
    return out


def _indented_tail(seg_list: list[Segment], idx: int) -> bool:
    """True when the first non-blank line from `idx` is indented plain text."""
    while idx < len(seg_list) and _is_blank(seg_list[idx]):
        idx += 1
    if idx == len(seg_list):
        return False
    line, protected = seg_list[idx]
    return not protected and line[:1] in " \t"


def normalize_lists(seg_list: list[Segment]) -> list[Segment]:
    """Restore the engine's broken lists over each block of item lines.

    The engine demotes a flat numbered list to alternately indented bullets whose
    text is the number, and strays a lone bullet one level deep. Both are
    valid CommonMark, so only the block shape shows them. A series of such
    bullets split by blank lines is a loose list and is restored too.
    """
    return _restore_loose_series(_walk_item_blocks(seg_list, _fix_list_block))


def _numbered_bullet(segment: Segment) -> tuple[_ListItem, int, str] | None:
    """Return the item, its number and delimiter for a `- N.` bullet, else None."""
    line, protected = segment
    if protected:
        return None
    item = _parse_list_item(line)
    if item is None or item.indent > 3 or item.marker not in _BULLET_MARKERS:
        return None
    m = _NUMBER_TEXT_RE.match(item.content)
    if m is None:
        return None
    return item, int(m.group(1)), m.group(2)


def _is_blank(segment: Segment) -> bool:
    line, protected = segment
    return not protected and not line.strip()


def _restore_loose_series(seg_list: list[Segment]) -> list[Segment]:
    """Turn `- N.` bullets split by blank lines into one ordered list.

    The series needs two or more items at one indent, consecutive numbers with
    one delimiter, and only blank lines between them. The blank lines stay.
    """
    out = list(seg_list)
    in_contents = contents_list_lines(seg_list)
    count = len(out)
    idx = 0
    while idx < count:
        first = None if idx in in_contents else _numbered_bullet(out[idx])
        if first is None:
            idx += 1
            continue
        series = [(idx, first)]
        probe = idx + 1
        while True:
            gap_end = probe
            while gap_end < count and _is_blank(out[gap_end]):
                gap_end += 1
            free = gap_end < count and gap_end not in in_contents
            nxt = _numbered_bullet(out[gap_end]) if free else None
            last_item, last_number, last_delim = series[-1][1]
            if (
                nxt is None
                or gap_end == probe
                or nxt[0].indent != last_item.indent
                or nxt[1] != last_number + 1
                or nxt[2] != last_delim
            ):
                break
            series.append((gap_end, nxt))
            probe = gap_end + 1
        if len(series) >= 2:
            stops = [pos for pos, _ in series[1:]] + [count]
            for (pos, (item, _number, _delim)), stop in zip(series, stops, strict=True):
                line, shift = _restore_item(item, item.indent)
                out[pos] = (line, False)
                if shift:
                    _shift_body(out, pos + 1, stop, item.indent, shift)
        idx = probe
    return out


def _shift_body(
    seg_list: list[Segment], start: int, stop: int, indent: int, delta: int
) -> None:
    """Shift in place the lines of an item's body, up to a line at its indent.

    A restored marker changes width, so the nested items and the continuation
    text under it move by the same delta to stay inside the item.
    """
    for pos in range(start, stop):
        line, protected = seg_list[pos]
        if protected:
            return
        if not line.strip():
            continue
        cur = len(line) - len(line.lstrip(" "))
        if cur <= indent:
            return
        seg_list[pos] = (" " * max(0, cur + delta) + line.lstrip(" "), False)


def separate_bold_list_marker(seg_list: list[Segment]) -> list[Segment]:
    """Insert the space the engine drops after a numbered marker demoted to bold."""
    return _walk_item_blocks(
        seg_list, lambda items, _open_tail: _separate_bold_marker_block(items)
    )


def _separate_bold_marker_block(items: list[_ListItem]) -> list[str]:
    """Rewrite one list block, adding a space at each glued bold marker.

    A block whose base indent is past three spaces is indented code.
    """
    base = min(it.indent for it in items)
    if base > 3:
        return [it.raw for it in items]
    out: list[str] = []
    for it in items:
        if _BOLD_NUMBER_MARKER_RE.match(it.content) is None:
            out.append(it.raw)
            continue
        content = _BOLD_NUMBER_MARKER_RE.sub(r"\1 ", it.content, count=1)
        out.append(f"{' ' * it.indent}{it.marker}{it.gap}{content}")
    return out


# A closed set of symbol-font bullets: an open class would prune real
# trailing punctuation, since the position check is permissive.
_BULLET_GLYPHS = "❚"

_TRAILING_BULLET_GLYPH_RE = re.compile(rf"^(?P<body>.*\S)\s+[{_BULLET_GLYPHS}]$")


def drop_stray_bullet_glyph(seg_list: list[Segment]) -> list[Segment]:
    """Drop a bullet glyph a converter left on the wrong line.

    Two positions only: trailing an item that opens with its own marker, and
    alone on a line. The same glyph elsewhere is content. A line indented
    past three spaces may be indented code and stays.
    """
    in_contents = contents_list_lines(seg_list)
    out: list[Segment] = []
    for idx, (line, protected) in enumerate(seg_list):
        if protected or idx in in_contents:
            out.append((line, protected))
            continue
        indent = len(line) - len(line.lstrip(" "))
        core = line.strip()
        if indent <= 3 and len(core) == 1 and core in _BULLET_GLYPHS:
            continue
        item = _parse_list_item(line)
        rewritten = line
        if item is not None and item.indent <= 3:
            match = _TRAILING_BULLET_GLYPH_RE.match(item.content)
            if match is not None:
                rewritten = (
                    f"{' ' * item.indent}{item.marker}{item.gap}{match.group('body')}"
                )
        out.append((rewritten, protected))
    return out


# U+2022 at the head of a line, within three spaces of the margin. Mid-line
# the same glyph is a separator.
_DINGBAT_BULLET_RE = re.compile(r"^( {0,3})•[ \t]+(?=\S)")


def promote_dingbat_bullet(seg_list: list[Segment]) -> list[Segment]:
    """Rewrite a line opening with a literal `•` glyph as a `-` bullet item.

    The engine carries a symbol-font bullet into the body as the character. A
    table row keeps the glyph as cell data. Runs before list de-nesting, so
    the promoted items form a block.
    """
    out: list[Segment] = []
    for line, protected in seg_list:
        rewritten = line
        if not protected and not has_cell_separator(line):
            rewritten = _DINGBAT_BULLET_RE.sub(r"\1- ", line, count=1)
        out.append((rewritten, protected))
    return out


# Cyrillic alphabets without the letters that a numbering scheme skips.
_CYR_LOWER = "".join(chr(c) for c in range(0x0430, 0x0450) if c != 0x0439)
_CYR_UPPER = "".join(chr(c) for c in range(0x0410, 0x0430) if c != 0x0419)
_LATIN_LOWER = "abcdefghijklmnopqrstuvwxyz"
_LATIN_UPPER = _LATIN_LOWER.upper()
_ALPHABETS = {
    "latin_lower": _LATIN_LOWER,
    "latin_upper": _LATIN_UPPER,
    "cyr_lower": _CYR_LOWER,
    "cyr_upper": _CYR_UPPER,
}
_LABEL = rf"\d{{1,9}}|[{_LATIN_LOWER}{_LATIN_UPPER}{_CYR_LOWER}{_CYR_UPPER}]"

# A scheme label at the head of bullet text: `(2)`, `2)`, `2.`, `b)`. A letter
# is a single one, so a roman `ii)` is no label.
_LABEL_TEXT_RE = re.compile(
    rf"^(?:\((?P<paren>{_LABEL})\)|(?P<bare>{_LABEL})(?P<delim>[.)]))(?=\s|$)"
)
_ORDERED_MARKER_RE = re.compile(r"^(\d{1,9})([.)])$")
_ROMAN_ONE_POS = _LATIN_LOWER.index("i") + 1


def _scheme_label(it: _ListItem) -> tuple[tuple[str, str], int] | None:
    """Return `((alphabet, form), value)` of the item's own number, or None."""
    ordered = _ORDERED_MARKER_RE.match(it.marker)
    if ordered is not None:
        return ("digit", ordered.group(2)), int(ordered.group(1))
    if it.marker not in _BULLET_MARKERS:
        return None
    m = _LABEL_TEXT_RE.match(it.content)
    if m is None:
        return None
    token = m.group("paren") or m.group("bare")
    form = "()" if m.group("paren") else m.group("delim")
    if token.isdigit():
        return ("digit", form), int(token)
    for name, alphabet in _ALPHABETS.items():
        pos = alphabet.find(token)
        if pos >= 0:
            return (name, form), pos + 1
    return None


def _lift_sequential(items: list[_ListItem]) -> list[_ListItem]:
    """Lift an item to the level of its predecessor when their numbers follow.

    Two adjacent items with consecutive numbers of one scheme are siblings. The
    deeper one moves to the predecessor's indent with its descendants.
    """
    items = list(items)
    for idx in range(1, len(items)):
        prev, cur = items[idx - 1], items[idx]
        if cur.indent <= prev.indent:
            continue
        prev_label, cur_label = _scheme_label(prev), _scheme_label(cur)
        if prev_label is None or cur_label is None:
            continue
        if prev_label[0] != cur_label[0] or cur_label[1] != prev_label[1] + 1:
            continue
        # `i)` under `h)` may open a roman sub-list.
        if cur_label[0][0].startswith("latin") and cur_label[1] == _ROMAN_ONE_POS:
            continue
        delta = prev.indent - cur.indent
        old_indent = cur.indent
        items[idx] = _reindent(cur, delta)
        _shift_descendants(items, idx + 1, old_indent, delta)
    return items


def _fix_list_block(items: list[_ListItem], open_tail: bool) -> list[str]:
    """Rewrite one list block with conservative repairs.

    Lift an item whose number follows its predecessor's (`_lift_sequential`),
    unless indented text continues the last item (`open_tail`), then restore
    a demoted numbered list (`_is_demoted_numbered`), or else flatten a lone
    spurious child (`_lone_child_index`). A real sub-list of two or more
    items stays; the ordered-marker guard keeps re-cleaning a no-op.
    """
    if len(items) < 2:
        return [it.raw for it in items]
    base = min(it.indent for it in items)
    # CommonMark puts a top-level marker within three spaces of the margin.
    # Deeper is indented code, which is not a protected zone.
    if base > 3:
        return [it.raw for it in items]
    if not open_tail:
        items = _lift_sequential(items)
        base = min(it.indent for it in items)
    if _is_demoted_numbered(items, base):
        return _restore_numbered_block(items, base)
    flatten = _lone_child_index(items, base)
    if flatten is not None:
        return [
            f"{' ' * base}{it.marker}{it.gap}{it.content}" if k == flatten else it.raw
            for k, it in enumerate(items)
        ]
    return [it.raw for it in items]


def _deeper_runs(items: list[_ListItem], base: int) -> list[tuple[int, int]]:
    """Index spans `[start, end)` past `base` that the outer count skips.

    A stretch past `base` with two or more items at its own shallowest depth
    is a nested list, which may restart at 1. A lone item there is a zigzag
    continuation of the outer count, so only its descendants form a span.
    """
    spans: list[tuple[int, int]] = []
    idx = 0
    count = len(items)
    while idx < count:
        if items[idx].indent <= base:
            idx += 1
            continue
        start = idx
        while idx < count and items[idx].indent > base:
            idx += 1
        stretch = items[start:idx]
        inner_base = min(it.indent for it in stretch)
        siblings = sum(1 for it in stretch if it.indent == inner_base)
        if siblings >= 2:
            spans.append((start, idx))
        elif idx - start > 1:
            spans.append((start + 1, idx))
    return spans


def _is_demoted_numbered(items: list[_ListItem], base: int) -> bool:
    """True when the block is the engine's demoted numbered list, not real nesting.

    At least two bullets carry a number as text, one of them at the base
    indent, and the numbers are consecutive. A gap (`2023.`, `2025.`) is bullet
    text: an ordered list would renumber it. Nested runs (`_deeper_runs`) are
    left out of the count.
    """
    skip = {k for start, end in _deeper_runs(items, base) for k in range(start, end)}
    numbers: list[int] = []
    at_base = False
    for k, it in enumerate(items):
        if k in skip or it.marker not in _BULLET_MARKERS:
            continue
        m = _NUMBER_TEXT_RE.match(it.content)
        if m is None:
            continue
        numbers.append(int(m.group(1)))
        if it.indent == base:
            at_base = True
    if len(numbers) < 2 or not at_base:
        return False
    return all(b == a + 1 for a, b in pairwise(numbers))


def _restore_numbered_block(items: list[_ListItem], base: int) -> list[str]:
    """Rewrite a confirmed demoted numbered block, recursing into deeper runs.

    A nested run is restored only if its own numbers qualify, and otherwise
    stays untouched; the flatten path and the indented-code guard do not apply
    inside a confirmed list. A restored marker changes width (`- ` to `1. `),
    so its descendants shift by the same delta to stay valid CommonMark.
    """
    items = list(items)
    spans = _deeper_runs(items, base)
    out: list[str] = []
    span_idx = 0
    idx = 0
    count = len(items)
    while idx < count:
        if span_idx < len(spans) and spans[span_idx][0] == idx:
            start, end = spans[span_idx]
            run = items[start:end]
            run_base = min(it.indent for it in run)
            if _is_demoted_numbered(run, run_base):
                out.extend(_restore_numbered_block(run, run_base))
            else:
                out.extend(it.raw for it in run)
            idx = end
            span_idx += 1
            continue
        it = items[idx]
        original_indent = it.indent
        new_line, shift = _restore_item(it, base)
        if shift:
            _shift_descendants(items, idx + 1, original_indent, shift)
        out.append(new_line)
        idx += 1
    return out


def _restore_item(it: _ListItem, base: int) -> tuple[str, int]:
    """Rewrite one item of a demoted numbered block; return its line and shift.

    A number-as-text bullet becomes an ordered marker at the base level. Any
    other item stays. `shift` is the change in prefix width.
    """
    if it.marker in _BULLET_MARKERS:
        m = _NUMBER_TEXT_RE.match(it.content)
        if m is not None:
            rest = it.content[m.end() :]
            gap_len = len(rest) - len(rest.lstrip(" "))
            old_prefix = it.indent + len(it.marker) + len(it.gap)
            new_prefix = base + len(m.group(1)) + len(m.group(2)) + gap_len
            return (
                f"{' ' * base}{m.group(1)}{m.group(2)}{rest}",
                new_prefix - old_prefix,
            )
    return it.raw, 0


def _reindent(it: _ListItem, delta: int) -> _ListItem:
    """Return `it` shifted by `delta` columns, its raw line rewritten to match."""
    new_indent = max(0, it.indent + delta)
    return _ListItem(
        raw=f"{' ' * new_indent}{it.marker}{it.gap}{it.content}",
        indent=new_indent,
        marker=it.marker,
        gap=it.gap,
        content=it.content,
    )


def _shift_descendants(
    items: list[_ListItem], start: int, parent_indent: int, delta: int
) -> None:
    """Shift in place each item from `start` deeper than `parent_indent`."""
    idx = start
    count = len(items)
    while idx < count and items[idx].indent > parent_indent:
        items[idx] = _reindent(items[idx], delta)
        idx += 1


def _lone_child_index(items: list[_ListItem], base: int) -> int | None:
    """Index of a single spurious child to flatten, or None.

    Exactly one item sits deeper than the base, after at least two base items.
    A block with an ordered marker keeps its nesting, which also keeps a
    restored list stable. A child with a number as text is a real subpoint.
    """
    if any(it.marker not in _BULLET_MARKERS for it in items):
        return None
    deeper = [k for k, it in enumerate(items) if it.indent > base]
    if len(deeper) != 1:
        return None
    child = deeper[0]
    if _NUMBER_TEXT_RE.match(items[child].content):
        return None
    flush_before = sum(1 for k in range(child) if items[k].indent == base)
    return child if flush_before >= 2 else None


# A wrapped line of prose holds several words. A shorter line above an item
# is an index head, a label, or a margin line.
_SPLIT_TAIL_MIN_WORDS = 4
# Words that the second half repeats from the first: a fragment emitted twice.
_SPLIT_RESTATED_MIN_WORDS = 4
_SPLIT_WORD_RE = re.compile(r"\w+")
# A legend entry opens with a symbol and its separator (`d2 : diameter`).
_LEGEND_HEAD_RE = re.compile(
    rf"^\S{{1,15}}\s*[:={chr(0x2259)}{chr(0x2261)}{chr(0x2013)}{chr(0x2014)}-]\s"
)
# A roman item number in lowercase (`ii)`, `iv.`) opens an item, not a word.
_ROMAN_ITEM_RE = re.compile(r"^[ivxlc]{1,6}[.)]")
# A symbol set in italics (`*x*`) opens a formula or a legend, not a clause.
_EMPHASIZED_SYMBOL_RE = re.compile(r"^[*_]+\w{1,2}[*_]+")
# An entry that closes on a conjunction after a semicolon (`...; and`) is a
# list entry before the last one, whatever its language.
_ENTRY_CONJUNCTION_RE = re.compile(r";\s*\w+$")
_NON_TEXT_OPENERS = ("|", ">", "<", "$$", "```", "~~~")
# A bullet glyph between words joins entries crushed onto one line: a row of
# a spec table or a list, not a sentence.
_INLINE_BULLET = f" {chr(0x2022)} "


def rejoin_split_list_items(
    seg_list: list[Segment], captions: tuple[str, ...]
) -> list[Segment]:
    """Join a bullet that carries on the sentence of the line above it.

    A layout model can cut a paragraph box at a wrapped line and read the rest
    as a list item: the item opens in lowercase, the line above breaks off
    mid-sentence. The item text joins that line and its marker goes. A line
    ending in a letter and a hyphen keeps the item text on a line of its own
    below, so the hyphen rejoin decides the word. A bullet followed by another
    lowercase bullet is an entry of a list and stays, and so does an entry of a
    contents list. `captions` is the `caption_labels` section of keywords.yaml.
    """
    out = list(seg_list)
    in_contents = contents_list_lines(out)
    kept = [idx in in_contents for idx in range(len(out))]
    in_math = display_block_lines(out)
    idx = 0
    while idx < len(out):
        item = None if in_math[idx] or kept[idx] else _split_item(out[idx])
        above = _line_above(out, idx) if item is not None else None
        if item is None or above is None or kept[above]:
            idx += 1
            continue
        tail = _split_tail(out[above][0], captions)
        if tail is None or not _carries_on(tail, item.content):
            idx += 1
            continue
        if _next_item_runs_on(out, idx):
            idx += 1
            continue
        line = out[above][0].rstrip()
        joined = (
            [(line, False), (item.content, False)]
            if _breaks_a_word(tail)
            else [(f"{line} {item.content}", False)]
        )
        out[above : idx + 1] = joined
        kept[above : idx + 1] = [False] * len(joined)
        in_math = display_block_lines(out)
        idx = above + len(joined)
    return out


def _split_item(segment: Segment) -> _ListItem | None:
    """The bullet item of `segment` when its text opens like a carried-on clause."""
    line, protected = segment
    if protected:
        return None
    item = _parse_list_item(line)
    if item is None or item.indent > 3 or item.marker not in _BULLET_MARKERS:
        return None
    head = item.content.lstrip("*_")
    if not second_half_runs_on(head) or _ROMAN_ITEM_RE.match(head):
        return None
    if declares_a_symbol(head) or _LEGEND_HEAD_RE.match(head):
        return None
    if _EMPHASIZED_SYMBOL_RE.match(item.content):
        return None
    # A short entry that closes no sentence is a list entry or a table value;
    # the rest of a sentence either runs long or closes it.
    words = _SPLIT_WORD_RE.findall(item.content)
    if len(words) < _SPLIT_TAIL_MIN_WORDS and not closes_sentence(
        demark_seam_end(item.content)
    ):
        return None
    return item


def _line_above(seg_list: list[Segment], idx: int) -> int | None:
    """Index of the line above `idx` past blank lines, or None at a protected one."""
    above = idx - 1
    while above >= 0 and _is_blank(seg_list[above]):
        above -= 1
    if above < 0 or seg_list[above][1]:
        return None
    return above


def _split_tail(line: str, captions: tuple[str, ...]) -> str | None:
    """The stripped end of `line` when it breaks off a sentence of prose, else None.

    The line is paragraph text or a list item whose text opens in uppercase:
    an item that opens in lowercase is an entry of a lowercase list. A
    heading, a table row, a caption, display math, and a page mark end no
    sentence that an item carries on.
    """
    core = line.strip()
    if page_mark_number(line) is not None:
        return None
    item = _parse_list_item(line)
    if item is not None:
        text = item.content
        if second_half_runs_on(text.lstrip("*_")) and not _breaks_a_word(text):
            return None
    elif (
        line.startswith(("    ", "\t"))
        or ATX_HEADING_RE.match(core)
        or core.startswith(_NON_TEXT_OPENERS)
        or has_cell_separator(core)
        or is_image_only_line(core)
        or is_math_only_line(core)
    ):
        return None
    else:
        text = core
    if _INLINE_BULLET in text:
        return None
    if caption_label_end(text.lstrip("*_"), captions, capitalized=False) is not None:
        return None
    tail = demark_seam_end(text)
    words = _SPLIT_WORD_RE.findall(tail)
    if len(words) < _SPLIT_TAIL_MIN_WORDS or words[-1].isdigit():
        return None
    if not first_half_runs_on(tail) or not any(ch.islower() for ch in tail):
        return None
    if _ENTRY_CONJUNCTION_RE.search(tail):
        return None
    # A hyphen after anything but a letter is a sign or a dash, not a break.
    if tail.endswith("-") and not _breaks_a_word(tail):
        return None
    return tail


def _carries_on(tail: str, content: str) -> bool:
    """True unless the item and the line repeat each other.

    A word on both sides of the seam is a catchword. The opening words of the
    item inside the line, or the closing words of the line inside the item,
    are a fragment emitted twice.
    """
    before = [word.casefold() for word in _SPLIT_WORD_RE.findall(tail)]
    after = [word.casefold() for word in _SPLIT_WORD_RE.findall(content)]
    if before and after and before[-1] == after[0]:
        return False
    size = _SPLIT_RESTATED_MIN_WORDS
    return not (_holds_run(before, after[:size]) or _holds_run(after, before[-size:]))


def _holds_run(words: list[str], run: list[str]) -> bool:
    """True when `run`, of the restated length, stands as one stretch in `words`."""
    if len(run) < _SPLIT_RESTATED_MIN_WORDS:
        return False
    return any(
        words[pos : pos + len(run)] == run for pos in range(len(words) - len(run) + 1)
    )


def _breaks_a_word(text: str) -> bool:
    """True when `text` ends in a letter and a hyphen: no list entry ends so."""
    tail = demark_seam_end(text)
    return tail.endswith("-") and tail[-2:-1].isalpha()


def _next_item_runs_on(seg_list: list[Segment], idx: int) -> bool:
    """True when the next line past blank lines is a bullet opening in lowercase.

    An item that breaks a word at its end runs on into that bullet, so the
    two are pieces of one sentence rather than entries of a list.
    """
    item = _parse_list_item(seg_list[idx][0])
    if item is not None and _breaks_a_word(item.content):
        return False
    nxt = idx + 1
    while nxt < len(seg_list) and _is_blank(seg_list[nxt]):
        nxt += 1
    if nxt == len(seg_list) or seg_list[nxt][1]:
        return False
    item = _parse_list_item(seg_list[nxt][0])
    return (
        item is not None
        and item.marker in _BULLET_MARKERS
        and second_half_runs_on(item.content.lstrip("*_"))
    )
