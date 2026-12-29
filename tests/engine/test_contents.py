"""A contents block with a text layer becomes a nested list.

Each printed row gives an entry or goes on with the entry above it. The
section number or the left edge of the entry gives its depth.
"""

from __future__ import annotations

from typing import Any

import pytest
from PIL import Image

from ._helpers import Loader

_CHAR = 10.0
_ROW = 30.0
_HEIGHT = 20.0
_PAGE_RIGHT = 800.0
_FONT = "Body"


def _line(text: str, left: float, top: float, font: str = _FONT) -> dict[str, Any]:
    chars = [
        {
            "char": char,
            "bbox": [left + i * _CHAR, top, left + (i + 1) * _CHAR, top + _HEIGHT],
            "font": font,
        }
        for i, char in enumerate(text)
    ]
    box = [left, top, left + len(text) * _CHAR, top + _HEIGHT]
    return {"text": text, "bbox": box, "chars": chars}


def _lines(*rows: tuple[float, str, str]) -> list[dict[str, Any]]:
    """The layer lines of rows given as the left edge, the title, and the page.

    The pages stand right-aligned in one column.
    """
    lines = []
    for idx, (left, title, page) in enumerate(rows):
        if title:
            lines.append(_line(title, left, idx * _ROW))
        if page:
            lines.append(_line(page, _PAGE_RIGHT - len(page) * _CHAR, idx * _ROW))
    return lines


class _Contents:
    """Runs the contents processor over pages of blocks with given lines."""

    def __init__(self, engine: Loader, monkeypatch: pytest.MonkeyPatch) -> None:
        self.engine = engine
        self.module = engine("marker.processors.contents")
        self.monkeypatch = monkeypatch
        self.types = engine("marker.schema").BlockTypes

    def document(
        self,
        pages: dict[int, list[list[dict[str, Any]]]],
        method: str = "pdftext",
        misread: frozenset[str] = frozenset(),
    ) -> Any:
        blocks = self.engine("marker.schema.blocks")
        box = self.engine("marker.schema.polygon").PolygonBox.from_bbox
        built = []
        for page_id, contents in pages.items():
            page = self.engine("marker.schema.groups.page").PageGroup(
                polygon=box([0, 0, 1000, 1000]),
                page_id=page_id,
                structure=[],
                text_extraction_method=method,
                misread_fonts=set(misread),
                lowres_image=Image.new("RGB", (1000, 1000), "white"),
                highres_image=Image.new("RGB", (1000, 1000), "white"),
            )
            for _ in contents:
                block = blocks.TableOfContents(
                    polygon=box([0, 0, 1000, 1000]), page_id=page_id
                )
                page.add_full_block(block)
                page.add_structure(block)
            built.append(page)

        def table_output(path: str, inputs: Any, **kwargs: Any) -> Any:
            assert path == "invented.pdf"
            return [pages[page_id] for page_id in kwargs["page_range"]]

        self.monkeypatch.setattr(self.module, "table_output", table_output)
        document = self.engine("marker.schema.document").Document(
            filepath="invented.pdf", pages=built
        )
        self.module.ContentsProcessor({})(document)
        return document

    def markdown(self, *pages: list[list[dict[str, Any]]]) -> list[str]:
        """The lines of the Markdown of `pages`, without the blank ones."""
        document = self.document(dict(enumerate(pages)))
        render = self.engine("marker.renderers.markdown").MarkdownRenderer({})
        return [line for line in render(document).markdown.split("\n") if line.strip()]


@pytest.fixture
def contents(engine: Loader, monkeypatch: pytest.MonkeyPatch) -> _Contents:
    return _Contents(engine, monkeypatch)


def test_section_numbers_give_the_depth(contents: _Contents) -> None:
    lines = _lines(
        (0, "1 Pumps", "5"),
        (30, "1.1 Rotors", "6"),
        (30, "1.1.1 Blades", "7"),
        (30, "1.2 Housings", "9"),
        (0, "2 Valves", "12"),
    )

    assert contents.markdown([lines]) == [
        "- 1 Pumps 5",
        "  - 1.1 Rotors 6",
        "    - 1.1.1 Blades 7",
        "  - 1.2 Housings 9",
        "- 2 Valves 12",
    ]


def test_numbers_at_one_margin_still_nest(contents: _Contents) -> None:
    lines = _lines(
        (0, "1 Pumps", "5"),
        (0, "1.1 Rotors", "6"),
        (0, "2 Valves", "12"),
        (0, "2.1 Seats", "13"),
        (0, "Index", "20"),
    )

    assert contents.markdown([lines]) == [
        "- 1 Pumps 5",
        "  - 1.1 Rotors 6",
        "- 2 Valves 12",
        "  - 2.1 Seats 13",
        "- Index 20",
    ]


def test_sections_nest_under_a_chapter_word(contents: _Contents) -> None:
    lines = _lines(
        (0, "Part I. Machines", "3"),
        (20, "Chapter 1. Pumps", "5"),
        (40, "1.1. Rotors", "6"),
        (20, "Chapter 2. Valves", "12"),
        (40, "2.1. Seats", "13"),
    )

    assert contents.markdown([lines]) == [
        "- Part I. Machines 3",
        "  - Chapter 1. Pumps 5",
        "    - 1.1. Rotors 6",
        "  - Chapter 2. Valves 12",
        "    - 2.1. Seats 13",
    ]


def test_indents_give_the_depth_of_entries_without_numbers(
    contents: _Contents,
) -> None:
    lines = _lines(
        (0, "Pumps", "5"),
        (30, "Rotors", "6"),
        (60, "Blades", "7"),
        (33, "Housings", "9"),
        (0, "Valves", "12"),
    )

    assert contents.markdown([lines]) == [
        "- Pumps 5",
        "  - Rotors 6",
        "    - Blades 7",
        "  - Housings 9",
        "- Valves 12",
    ]


def test_full_row_goes_on_below(contents: _Contents) -> None:
    title = "1.1 Rotors of the pumps that run in cold water and in warm"
    lines = _lines(
        (0, "1 Pumps", "5"),
        (30, title, ""),
        (30, "saltwater basins", "6"),
        (30, "1.2 Housings", "9"),
    )

    assert contents.markdown([lines]) == [
        "- 1 Pumps 5",
        f"  - {title} saltwater basins 6",
        "  - 1.2 Housings 9",
    ]


def test_short_row_without_a_page_is_an_entry(contents: _Contents) -> None:
    lines = _lines(
        (0, "Machines", ""),
        (0, "Pumps that run in cold water and in warm water", "5"),
        (0, "Valves", "12"),
        (0, "Seats", "13"),
    )

    assert contents.markdown([lines])[:2] == [
        "- Machines",
        "- Pumps that run in cold water and in warm water 5",
    ]


def test_indent_after_open_rows_only_is_a_continuation(contents: _Contents) -> None:
    lines = _lines(
        (0, "LECTURE 1 PUMPS", ""),
        (90, "AND THEIR ROTORS", "5"),
        (0, "LECTURE 2 VALVES AND SEATS", "9"),
        (0, "LECTURE 3 HOUSINGS", ""),
        (90, "OF CAST IRON", ""),
        (90, "AND STEEL", "12"),
    )

    assert contents.markdown([lines]) == [
        "- LECTURE 1 PUMPS AND THEIR ROTORS 5",
        "- LECTURE 2 VALVES AND SEATS 9",
        "- LECTURE 3 HOUSINGS OF CAST IRON AND STEEL 12",
    ]


def test_indent_after_one_closed_entry_is_a_level(contents: _Contents) -> None:
    lines = _lines(
        (0, "PART 1 PUMPS", ""),
        (90, "Rotors", "5"),
        (90, "Blades", "9"),
        (0, "PART 2 VALVES", ""),
        (90, "Seats", "12"),
    )

    assert contents.markdown([lines]) == [
        "- PART 1 PUMPS",
        "  - Rotors 5",
        "  - Blades 9",
        "- PART 2 VALVES",
        "  - Seats 12",
    ]


def test_contents_without_pages_keeps_each_row(contents: _Contents) -> None:
    lines = _lines(
        (0, "Pumps and their rotors", ""),
        (30, "Blades of cast iron", ""),
        (30, "Housings", ""),
        (0, "Valves", ""),
    )

    assert contents.markdown([lines]) == [
        "- Pumps and their rotors",
        "  - Blades of cast iron",
        "  - Housings",
        "- Valves",
    ]


def test_wrapped_word_keeps_its_hyphen_for_the_cleaning(contents: _Contents) -> None:
    title = "1.1 Rotors of the pumps that run in cold and in warm salt"
    lines = _lines(
        (0, "1 Pumps", "5"),
        (30, title + "\x02", ""),
        (30, "water", "6"),
        (30, "1.2 Housings", "9"),
    )

    assert contents.markdown([lines])[1] == f"  - {title}\N{SOFT HYPHEN}water 6"


def test_unspaced_script_wraps_without_a_space(contents: _Contents) -> None:
    head, tail = "\u6cf5" * 60, "\u9600" * 5
    lines = _lines((0, head, ""), (0, tail, "5"), (0, head[:9], "6"), (0, tail, "7"))

    assert contents.markdown([lines])[0] == f"- {head}{tail} 5"


def test_page_that_opens_inside_the_tree_uses_the_last_page(
    contents: _Contents,
) -> None:
    first = _lines(
        (0, "Machines", "1"),
        (20, "1 Pumps", "5"),
        (40, "1.1 Rotors", "6"),
    )
    second = _lines(
        (20, "1.1.1 Blades", "7"),
        (20, "1.2 Housings", "9"),
        (0, "2 Valves", "12"),
        (20, "2.1 Seats", "13"),
    )

    document = contents.document({0: [first], 1: [second]})

    depths = [
        [entry.depth for entry in block.entries]
        for block in document.contained_blocks([contents.types.TableOfContents])
    ]
    assert depths[0] == [0, 1, 2]
    assert depths[1][:2] == [3, 2]


def test_contents_after_a_gap_starts_anew(contents: _Contents) -> None:
    first = _lines((0, "Machines", "1"), (20, "1 Pumps", "5"), (40, "1.1 Rotors", "6"))
    second = _lines((0, "1.1.1 Blades", "7"))

    document = contents.document({0: [first], 5: [second]})

    blocks = document.contained_blocks([contents.types.TableOfContents])
    assert [entry.depth for entry in blocks[1].entries] == [2]


def test_line_of_two_blocks_stays_in_the_first(contents: _Contents) -> None:
    lines = _lines(
        (0, "1 Pumps", "5"),
        (30, "1.1 Rotors", "6"),
        (0, "2 Valves", "12"),
        (30, "2.1 Seats", "13"),
    )

    assert contents.markdown([lines[:6], lines[2:], lines[4:6]]) == [
        "- 1 Pumps 5",
        "  - 1.1 Rotors 6",
        "- 2 Valves 12",
        "- 2.1 Seats 13",
    ]


@pytest.mark.parametrize(
    ("title", "page", "expected"),
    [
        ("1. Scope", "3", "- 1\\. Scope 3"),
        ("1) Scope", "3", "- 1\\) Scope 3"),
        ("1.2. Scope", "3", "- 1.2. Scope 3"),
        ("- Scope", "3", "- \\- Scope 3"),
        ("\N{BULLET} Scope", "3", "- Scope 3"),
        ("Load < 5 & more", "3", "- Load < 5 & more 3"),
    ],
)
def test_entry_text_opens_no_other_markup(
    contents: _Contents, title: str, page: str, expected: str
) -> None:
    assert contents.markdown([_lines((0, title, page))]) == [expected]


@pytest.mark.parametrize(
    ("printed", "expected"),
    [
        ("Scope .......... 3", "Scope 3"),
        ("Scope . . . . . 3", "Scope 3"),
        ("Scope.....3", "Scope 3"),
        ("Scope \N{HORIZONTAL ELLIPSIS} 3", "Scope 3"),
        ("Scope - - - - - 3", "Scope 3"),
        ("Scope ..........", "Scope"),
        ("Seals etc. 3", "Seals etc. 3"),
        ("Scope A-3", "Scope A-3"),
        ("Scope 2-16", "Scope 2-16"),
        ("Preface ..... xiv", "Preface xiv"),
        ("Sizes 5 - 12", "Sizes 5 - 12"),
        ("Release v.2", "Release v.2"),
    ],
)
def test_leader_goes_and_the_text_stays(
    contents: _Contents, printed: str, expected: str
) -> None:
    assert contents.markdown([[_line(printed, 0, 0)]]) == [f"- {expected}"]


def test_number_left_of_the_page_column_belongs_to_the_title(
    contents: _Contents,
) -> None:
    lines = _lines(
        (0, "1.1 Threads of the pumps by STANDARD 475", ""),
        (90, "and their gauges", "5"),
        (0, "1.2 Housings", "9"),
        (0, "1.3 Seats", "12"),
        (0, "1.4 Blades", "14"),
    )

    assert contents.markdown([lines])[:2] == [
        "- 1.1 Threads of the pumps by STANDARD 475 and their gauges 5",
        "- 1.2 Housings 9",
    ]


def test_page_that_touches_its_title_is_a_page(contents: _Contents) -> None:
    title = "1.4 " + "Blades" * 12
    lines = _lines(
        (0, "1.1 Rotors", "5"),
        (0, "1.2 Housings", "9"),
        (0, "1.3 Seats", "12"),
        (_PAGE_RIGHT - 78 * _CHAR, title + "14", ""),
    )

    assert contents.markdown([lines])[-1] == f"- {title} 14"


def test_page_alone_on_its_row_closes_the_entry(contents: _Contents) -> None:
    lines = _lines(
        (0, "1.1 Rotors", "5"),
        (0, "1.2 Housings of the pumps", ""),
        (0, "", "9"),
        (0, "1.3 Seats", "12"),
    )

    assert contents.markdown([lines]) == [
        "- 1.1 Rotors 5",
        "- 1.2 Housings of the pumps 9",
        "- 1.3 Seats 12",
    ]


@pytest.mark.parametrize(
    ("method", "misread", "lines"),
    [
        ("surya", frozenset(), _lines((0, "1 Pumps", "5"))),
        ("pdftext", frozenset({_FONT}), _lines((0, "1 Pumps", "5"))),
        ("pdftext", frozenset(), []),
    ],
    ids=["ocr-page", "misread-font", "no-lines"],
)
def test_block_without_a_sound_layer_goes_to_the_table_processor(
    contents: _Contents,
    method: str,
    misread: frozenset[str],
    lines: list[dict[str, Any]],
) -> None:
    document = contents.document({0: [lines]}, method, misread)

    processor = contents.engine("marker.processors.table").TableProcessor(
        None, None, None
    )
    assert len(processor.table_blocks(document, document.pages[0])) == 1


def test_table_processor_leaves_a_read_contents(contents: _Contents) -> None:
    document = contents.document({0: [_lines((0, "1 Pumps", "5"))]})

    processor = contents.engine("marker.processors.table").TableProcessor(
        None, None, None
    )
    assert processor.table_blocks(document, document.pages[0]) == []
