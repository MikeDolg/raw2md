"""Reads a printed contents written as a nested bullet list (`- 2.1 Steel 6`).

A page number closes the entry and has no mark of its own, so it looks like the
number of a title (`Chapter 7`). Only the whole list tells them apart: its
pages do not fall from entry to entry. A list where most entries end on such a
page is a contents, with or without a contents heading above it. The heading
rules read the levels from it, and the list rules leave it as it stands.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from dataclasses import dataclass
from fractions import Fraction

from raw2md.cleaning.segments import LIST_ITEM_RE
from raw2md.mdtext.lines import is_thematic_break
from raw2md.mdtext.pages import page_mark_number
from raw2md.mdtext.zones import Segment

# A strictly formed upper-case roman numeral. An all-roman word (`MIX`) still
# passes, so each reader needs a guard of its own against a one-off.
ROMAN_NUMERAL = (
    r"(?=[IVXLCDM])M{0,4}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})"
)
_ROMAN_VALUES = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}

# The dot leader a typesetter runs between an entry's title and its page. Two
# leader characters at the least, so a single dot -- the one that closes a
# section number, `1.1` -- is left where it stands.
CONTENTS_LEADER_RE = re.compile(r"(?:[.·•…_][ \t]*){2,}")

# The last word of an entry when it can be a page: a number, a chapter-page
# pair (`2-16`), an appendix page (`A-3`), or a roman folio.
_LAST_WORD_RE = re.compile(r"^(?P<title>.*\S)\s+(?P<last>\S+)$")
_ARABIC_PAGE_RE = re.compile(
    r"^(\d{1,4})(?:[-–](\d{1,4}))?$"  # noqa: RUF001 -- printed en dash
)
_APPENDIX_PAGE_RE = re.compile(r"^([A-Z]{1,2})-(\d{1,3})$")
_ROMAN_PAGE_RE = re.compile(rf"^{ROMAN_NUMERAL}$")

# The escaped mark of a number that opens an entry (`1\. Scope`): without the
# escape, markdown reads a list inside the item.
_ESCAPED_NUMBER_RE = re.compile(r"^(\d+)\\([.)])")

# Pages that make a contents. Two numbers in a row rise by chance.
_CONTENTS_LIST_MIN_PAGES = 3

# Share of the closing numbers that rise. A contents that restarts for its list
# of figures keeps 0.68; a bibliography that ends on back references has 0.53.
_CONTENTS_LIST_MIN_RISING_SHARE = Fraction(2, 3)

# A page as an ordered key: the roman folios of the front matter come first, and
# the appendices last.
_Page = tuple[int, ...]
_ROMAN, _ARABIC, _APPENDIX = 0, 1, 2


@dataclass(frozen=True)
class ContentsListEntry:
    """One entry of a contents list: its line, nesting depth, and title.

    `paged` when the entry ended on a page, which `title` no longer holds.
    """

    idx: int
    depth: int
    title: str
    paged: bool


@dataclass(frozen=True)
class _Item:
    """A bullet item with its last word read as a page where it can be one."""

    idx: int
    indent: int
    text: str
    title: str
    page: _Page | None


def contents_lists(seg_list: list[Segment]) -> list[list[ContentsListEntry]]:
    """Every contents list of the body, in reading order.

    Lists that only blank lines and page marks part are pages of one contents
    as long as the page numbers go on. A restart opens the next contents, such
    as the translation printed beside the first.
    """
    lists: list[list[ContentsListEntry]] = []
    for run in _item_runs(seg_list):
        for items in _split_at_restarts(_without_label_pages(run)):
            paged = _rising_pages(items)
            if _is_contents(items, paged):
                lists.append(_entries(items, paged))
    return lists


def contents_list_lines(seg_list: list[Segment]) -> frozenset[int]:
    """The index of every line that a contents list of the body holds."""
    return frozenset(
        entry.idx for entries in contents_lists(seg_list) for entry in entries
    )


def roman_to_int(numeral: str) -> int:
    """The integer a canonical roman numeral (`ROMAN_NUMERAL`) spells out."""
    total = 0
    previous = 0
    for letter in reversed(numeral):
        value = _ROMAN_VALUES[letter]
        total += value if value >= previous else -value
        previous = value
    return total


def _is_contents(items: list[_Item], paged: frozenset[int]) -> bool:
    """True when most of `items` end on a page and the list is no indented code.

    One page at least is no roman folio: single letters (`Vitamin C`) read as folios.
    """
    pages = [(item.idx, item.page) for item in items if item.page is not None]
    return (
        items[0].indent <= 3
        and len(paged) >= _CONTENTS_LIST_MIN_PAGES
        and len(paged) * 2 > len(items)
        and len(paged) >= len(pages) * _CONTENTS_LIST_MIN_RISING_SHARE
        and any(page[0] != _ROMAN for idx, page in pages if idx in paged)
    )


def _item_runs(seg_list: list[Segment]) -> list[list[list[_Item]]]:
    """Bullet blocks of adjacent lines, grouped where only a page gap parts them."""
    runs: list[list[list[_Item]]] = []
    run: list[list[_Item]] = []
    adjacent = False
    for idx, (line, protected) in enumerate(seg_list):
        item = None if protected else _bullet_item(idx, line)
        if item is not None:
            if adjacent:
                run[-1].append(item)
            else:
                run.append([item])
            adjacent = True
            continue
        adjacent = False
        if run and (protected or (line.strip() and page_mark_number(line) is None)):
            runs.append(run)
            run = []
    if run:
        runs.append(run)
    return runs


def _bullet_item(idx: int, line: str) -> _Item | None:
    match = LIST_ITEM_RE.match(line)
    if match is None or match.group(2) not in "-*+" or is_thematic_break(line.strip()):
        return None
    text = CONTENTS_LEADER_RE.sub(" ", match.group(4))
    text = _ESCAPED_NUMBER_RE.sub(r"\1\2", " ".join(text.split()))
    last = _LAST_WORD_RE.match(text)
    page = None if last is None else _page(last["last"].strip("*"))
    title = text if last is None or page is None else last["title"]
    return _Item(idx, len(match.group(1)), text, title, page)


def _page(word: str) -> _Page | None:
    """The page `word` can name, or None. A folio in mixed case is a word."""
    arabic = _ARABIC_PAGE_RE.match(word)
    if arabic is not None:
        return (_ARABIC, *(int(part) for part in arabic.groups() if part is not None))
    appendix = _APPENDIX_PAGE_RE.match(word)
    if appendix is not None:
        letters, number = appendix.groups()
        return (_APPENDIX, *(ord(letter) for letter in letters), int(number))
    if (word.islower() or word.isupper()) and _ROMAN_PAGE_RE.match(word.upper()):
        return (_ROMAN, roman_to_int(word.upper()))
    return None


def _without_label_pages(run: list[list[_Item]]) -> list[list[_Item]]:
    """`run` with no page in entries that count by one under one name.

    `Chapter 1` and `Chapter 2` rise as pages do, but the number is their own.
    """
    last_by_name: dict[str, _Item] = {}
    labels: set[int] = set()
    for item in (item for block in run for item in block):
        if item.page is None:
            continue
        previous = last_by_name.get(item.title)
        if (
            previous is not None
            and previous.page is not None
            and item.page == (*previous.page[:-1], previous.page[-1] + 1)
        ):
            labels.update((previous.idx, item.idx))
        last_by_name[item.title] = item
    if not labels:
        return run
    return [
        [
            _Item(item.idx, item.indent, item.text, item.text, None)
            if item.idx in labels
            else item
            for item in block
        ]
        for block in run
    ]


def _split_at_restarts(run: list[list[_Item]]) -> list[list[_Item]]:
    """The blocks of `run` joined while the pages of one go on in the next.

    A block joins when at least half of its own rising pages still rise after
    the blocks before it. A block without pages states no such thing.
    """
    groups: list[list[_Item]] = []
    tails: list[_Page] = []
    for block in run:
        own = _extended_tails([], block)
        joined = _extended_tails(tails, block)
        if groups and own and (len(joined) - len(tails)) * 2 >= len(own):
            groups[-1].extend(block)
            tails = joined
        else:
            groups.append(list(block))
            tails = own
    return groups


def _extended_tails(tails: list[_Page], items: list[_Item]) -> list[_Page]:
    """`tails` past `items`: the smallest last page of a rise of each length."""
    out = list(tails)
    for item in items:
        if item.page is None:
            continue
        place = bisect_right(out, item.page)
        out[place : place + 1] = [item.page]
    return out


def _rising_pages(items: list[_Item]) -> frozenset[int]:
    """Lines of the longest stretch of page numbers that never fall."""
    tails: list[_Page] = []
    ends: list[_Item] = []
    before: dict[int, _Item | None] = {}
    for item in items:
        if item.page is None:
            continue
        place = bisect_right(tails, item.page)
        tails[place : place + 1] = [item.page]
        ends[place : place + 1] = [item]
        before[item.idx] = ends[place - 1] if place else None
    paged: set[int] = set()
    current = ends[-1] if ends else None
    while current is not None:
        paged.add(current.idx)
        current = before[current.idx]
    return frozenset(paged)


def _entries(items: list[_Item], paged: frozenset[int]) -> list[ContentsListEntry]:
    """`items` as entries, their indents read as nesting depths."""
    entries: list[ContentsListEntry] = []
    open_indents: list[int] = []
    for item in items:
        while open_indents and open_indents[-1] >= item.indent:
            open_indents.pop()
        has_page = item.idx in paged
        entries.append(
            ContentsListEntry(
                idx=item.idx,
                depth=len(open_indents),
                title=item.title if has_page else item.text,
                paged=has_page,
            )
        )
        open_indents.append(item.indent)
    return entries
