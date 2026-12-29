"""Tests for a printed contents written as a nested list.

The heading rules read the levels from it, and the list rules leave it alone.
"""

from __future__ import annotations

import pytest

from raw2md.cleaner import clean_in_place
from raw2md.cleaning import printed_outline
from raw2md.cleaning.contents_lists import contents_lists
from raw2md.keywords import default_keywords
from raw2md.mdtext.pages import page_mark
from raw2md.mdtext.zones import segments
from raw2md.source_outline import SourceOutline

KEYWORDS = default_keywords()

_NUMBERED = (
    "- 1\\. Scope 3\n"
    "- 2 Materials 5\n"
    "  - 2.1 Steel 6\n"
    "    - 2.1.1 Heat treatment 7\n"
    "- 3 Tests 9\n"
)


def _outline(*lists: str) -> SourceOutline:
    """What the contents of `lists`, one per printed page, states."""
    return printed_outline(segments("# Contents\n\n" + "\n".join(lists)), KEYWORDS)


def _read(text: str) -> list[list[tuple[int, str, bool]]]:
    """Every contents list of `text`, an entry as its depth, title, and page."""
    return [
        [(entry.depth, entry.title, entry.paged) for entry in entries]
        for entries in contents_lists(segments(text))
    ]


# ---- reading the entries -----------------------------------------------------


def test_an_entry_gives_its_depth_its_number_and_its_title_past_the_page() -> None:
    assert _read(_NUMBERED) == [
        [
            (0, "1. Scope", True),
            (0, "2 Materials", True),
            (1, "2.1 Steel", True),
            (2, "2.1.1 Heat treatment", True),
            (0, "3 Tests", True),
        ]
    ]


def test_a_number_that_breaks_the_order_of_the_pages_belongs_to_the_title() -> None:
    text = "- Loads 12\n  - Steel 13\n- Chapter 7\n  - Bending 14\n  - Torsion 18\n"
    assert _read(text) == [
        [
            (0, "Loads", True),
            (1, "Steel", True),
            (0, "Chapter 7", False),
            (1, "Bending", True),
            (1, "Torsion", True),
        ]
    ]


def test_chapters_that_count_by_one_carry_no_page() -> None:
    # The first number does not break the order, but the series gives it away.
    text = (
        "- Chapter 1\n  - Bending 4\n  - Torsion 8\n"
        "- Chapter 2\n  - Steel 12\n  - Copper 14\n"
    )
    titles = [title for _, title, paged in _read(text)[0] if not paged]
    assert titles == ["Chapter 1", "Chapter 2"]


@pytest.mark.parametrize(
    ("line", "title"),
    [
        ("- Scope . . . . 4", "Scope"),
        ("- Scope ...4", "Scope"),
        ("- Scope 1-4", "Scope"),
        ("- *Scope* 4", "*Scope*"),
    ],
)
def test_the_page_and_the_leader_leave_the_title(line: str, title: str) -> None:
    text = f"- Preface ix\n{line}\n- Loads 4-2\n- Index 9\n"
    assert _read(text)[0][:2] == [(0, "Preface", True), (0, title, True)]


def test_pages_of_one_contents_read_as_one_list() -> None:
    # The page mark goes when the cleaning ends; the short last page joins.
    text = f"{_NUMBERED}\n{page_mark(3)}\n- 4 Repair 12\n- Index 15\n"
    assert [len(entries) for entries in _read(text)] == [7]


def test_a_contents_whose_pages_start_over_is_a_list_of_its_own() -> None:
    translated = "- 1 Zweck 3\n- 2 Stoffe 5\n  - 2.1 Stahl 6\n- 3 Tests 9\n"
    assert [len(entries) for entries in _read(f"{_NUMBERED}\n{translated}")] == [5, 4]


@pytest.mark.parametrize(
    "text",
    [
        "- Set the belt\n- Close the door 2\n- Start the drive 3\n",
        "- Belt 40\n- Door 12\n- Drive 31\n- Cover 7\n",
        "- Vitamin C\n- Vitamin D\n- Vitamin M\n",
        (
            "- 1. Doe A. Loads. 2, 14\n- 2. Roe B. Steel. 10\n- 3. Poe C. Welds. 8\n"
            "- 4. Moe D. Creep. 14\n- 5. Coe E. Bolts. 2\n- 6. Low F. Nuts. 10\n"
        ),
        "text\n\n    - Belt 3\n    - Door 5\n    - Drive 8\n",
    ],
    ids=["too few pages", "falling numbers", "letters", "references", "code"],
)
def test_another_list_is_no_contents(text: str) -> None:
    assert _read(text) == []


# ---- the levels it states ----------------------------------------------------


def test_a_numbered_contents_list_states_the_levels() -> None:
    outline = _outline(_NUMBERED)
    assert outline.title_count == 5
    assert outline.level_for("1 Scope") == 1
    assert outline.level_for("2.1 Steel") == 2
    assert outline.level_for("2.1.1 Heat treatment") == 3


def test_a_contents_list_with_indents_only_states_the_levels() -> None:
    outline = _outline(
        "- Contents Page\n- Loads 3\n  - Bending 3\n  - Torsion 5\n- Tests 9\n"
    )
    assert outline.title_count == 4
    assert outline.level_for("Loads") == 1
    assert outline.level_for("Torsion") == 2


def test_the_nesting_keeps_a_numbered_chapter_under_its_part() -> None:
    outline = _outline(
        "- Part A 3\n  - 1 Loads 3\n    - 1.1 Bending 4\n    - Exercises 8\n"
        "- Part B 9\n  - 2 Tests 9\n    - 2.1 Creep 10\n"
    )
    assert outline.level_for("Part B") == 1
    assert outline.level_for("2 Tests") == 2
    assert outline.level_for("2.1 Creep") == 3
    assert outline.level_for("Exercises") == 3


def test_a_page_that_opens_inside_the_tree_takes_its_depth_from_the_numbers() -> None:
    # The heading between the lists keeps the pages apart.
    outline = printed_outline(
        segments(
            f"# Contents\n\n{_NUMBERED}\nHandbook\n\n"
            "- 3.1 Creep 10\n  - 3.1.1 Samples 11\n- 3.2 Fatigue 14\n"
        ),
        KEYWORDS,
    )
    assert outline.title_count == 8
    assert outline.level_for("3.1 Creep") == 2
    assert outline.level_for("3.1.1 Samples") == 3


def test_a_next_page_inside_the_tree_keeps_the_levels_above_it() -> None:
    outline = _outline(
        "- Part A 3\n  - Chapter Loads 3\n    - 1.1 Bending 4\n",
        f"{page_mark(2)}\n- 1.2 Torsion 6\n- 1.3 Creep 8\n",
    )
    assert outline.level_for("Part A") == 1
    assert outline.level_for("Chapter Loads") == 2
    assert outline.level_for("1.1 Bending") == 3
    assert outline.level_for("1.3 Creep") == 3


def test_a_chapter_on_a_next_page_stands_above_its_sections() -> None:
    outline = _outline(
        "- Part A 3\n  - 1 Loads 3\n    - 1.1 Bending 4\n",
        f"{page_mark(2)}\n- 1.2 Torsion 6\n- 1.3 Creep 8\n- 2 Tests 9\n",
    )
    assert outline.level_for("1.3 Creep") == 3
    assert outline.level_for("2 Tests") == 2


def test_a_new_part_below_a_continuation_keeps_its_nesting() -> None:
    outline = _outline(
        "- Part A 3\n  - Chapter Loads 3\n    - 1.1 Bending 4\n",
        (
            f"{page_mark(2)}\n- 1.2 Torsion 6\n- Part B 9\n"
            "  - Chapter Tests 9\n    - 2.1 Creep 10\n"
        ),
    )
    assert outline.level_for("1.2 Torsion") == 3
    assert outline.level_for("Part B") == 1
    assert outline.level_for("Chapter Tests") == 2


def test_appendix_pages_close_the_entries() -> None:
    text = "- Loads A-3\n- Tests A-8\n  - Creep A-9\n"
    assert _read(text) == [[(0, "Loads", True), (0, "Tests", True), (1, "Creep", True)]]


def test_a_contents_list_that_lost_its_nesting_ranks_by_the_numbers() -> None:
    outline = _outline("- 1 Loads 3\n- 1.1 Bending 4\n- 1.1.1 Beams 5\n- 2 Tests 9\n")
    assert outline.level_for("1 Loads") == 1
    assert outline.level_for("1.1 Bending") == 2
    assert outline.level_for("1.1.1 Beams") == 3


def test_a_flat_contents_list_without_numbers_states_nothing() -> None:
    assert not _outline("- Loads 3\n- Tests 9\n- Repair 12\n").has_outline


def test_a_chapter_without_a_page_keeps_its_number_in_the_title() -> None:
    outline = _outline(
        "- Loads 60\n  - Steel 61\n- Chapter 7\n  - Bending 74\n  - Torsion 78\n"
    )
    assert outline.level_for("Chapter 7") == 1
    assert outline.level_for("Bending") == 2


def test_a_list_past_the_contents_states_no_level() -> None:
    text = f"# Scope\n\n{_NUMBERED}"
    assert not printed_outline(segments(text), KEYWORDS).has_outline


# ---- the whole cleaning ------------------------------------------------------


def test_the_headings_take_the_levels_of_a_contents_list() -> None:
    contents = (
        "- Loads 3\n  - Bending 3\n  - Torsion 5\n"
        "- Tests 9\n  - Creep 9\n  - Fatigue 12\n"
    )
    text = (
        f"# Contents\n\n{contents}\n"
        "### Loads\n\n## Bending\n\n#### Torsion\n\n## Tests\n\n# Creep\n\n## Fatigue\n"
    )
    cleaned = clean_in_place(text)
    assert cleaned == (
        f"# Contents\n\n{contents}\n"
        "# Loads\n\n## Bending\n\n## Torsion\n\n# Tests\n\n## Creep\n\n## Fatigue\n"
    )
    assert clean_in_place(cleaned) == cleaned


@pytest.mark.parametrize(
    "contents",
    [
        "- Loads 3\n- Tests 9\n  - Creep 9\n- Repair 12\n",
        "- 1. Loads 3\n- 2. Tests 9\n- 3. Repair 12\n",
        "- 1. Loads 3\n\n- 2. Tests 9\n\n- 3. Repair 12\n",
        (
            "- Loads on the whole frame 3\n- Tests of the main drive and\n"
            "  - of the cover plates 9\n- Repair 12\n- Index 15\n"
        ),
    ],
    ids=["lone child", "numbers", "loose numbers", "lowercase entry"],
)
def test_the_list_rules_leave_a_contents_list_as_it_stands(contents: str) -> None:
    assert clean_in_place(contents) == contents


def test_the_list_above_a_contents_list_ends_where_it_starts() -> None:
    contents = "- 1. Loads 3\n- 2. Tests 9\n- 3. Repair 12\n"
    text = f"1. Notes\n{contents}"
    assert clean_in_place(text).endswith(contents)


def test_a_loose_list_takes_no_item_of_a_contents_list() -> None:
    contents = "- 2. Tests 9\n- 3. Repair 12\n- 4. Index 15\n"
    text = f"- 1. Review 92\n\n{contents}"
    assert clean_in_place(text).endswith(contents)


def test_an_ordinary_list_is_still_repaired() -> None:
    assert clean_in_place("- Loads\n- Tests\n  - Creep\n- Repair 12\n") == (
        "- Loads\n- Tests\n- Creep\n- Repair 12\n"
    )
    assert clean_in_place("- 1. Loads\n- 2. Tests\n- 3. Repair 12\n") == (
        "1. Loads\n2. Tests\n3. Repair 12\n"
    )
