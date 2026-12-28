"""Tests for the source outline witness: entry reading, title lookup, conflicts."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from pdf_fixtures import blank_pages, write_pdf

from raw2md.source_outline import SourceOutline


def _make_pdf(path: Path, toc: list[tuple[int, str, int]], *, pages: int = 3) -> None:
    """Write a PDF of `pages` blank pages carrying `toc` as its outline."""
    write_pdf(path, blank_pages(pages), outline=toc)


def test_witness_reads_the_outline_of_a_pdf(tmp_path: Path) -> None:
    source = tmp_path / "book.pdf"
    _make_pdf(source, [(1, "1 Introduction", 1), (2, "1.1 Scope", 2)])

    witness = SourceOutline.from_source(source)

    assert witness.has_outline is True
    assert witness.title_count == 2
    assert witness.level_for("1 Introduction") == 1
    assert witness.level_for("1.1 Scope") == 2


def test_witness_is_empty_for_a_pdf_without_bookmarks(tmp_path: Path) -> None:
    source = tmp_path / "plain.pdf"
    _make_pdf(source, [])

    witness = SourceOutline.from_source(source)

    assert witness.has_outline is False
    assert witness.level_for("anything") is None


def _one_per_page(path: Path, titles: list[str]) -> SourceOutline:
    """The witness of a PDF that bookmarks page N with `titles[N - 1]`."""
    toc = [(1, title, page) for page, title in enumerate(titles, start=1)]
    _make_pdf(path, toc, pages=len(titles))
    return SourceOutline.from_source(path)


@pytest.mark.parametrize(
    "titles",
    [
        [f"PAG{page:04d}" for page in range(1, 21)],
        ["Page 1 - cover", *(f"Page {page} - body" for page in range(2, 21))],
        ["Cover", *(f"Sheet {page}" for page in range(2, 21))],
    ],
    ids=["code", "word", "unnumbered-cover"],
)
def test_bookmarks_that_only_label_the_pages_state_nothing(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, titles: list[str]
) -> None:
    with caplog.at_level(logging.INFO, logger="raw2md"):
        witness = _one_per_page(tmp_path / "scan.pdf", titles)

    assert witness.has_outline is False
    assert "only label the pages" in caplog.text


def test_numbered_chapters_of_a_book_are_not_page_labels(tmp_path: Path) -> None:
    source = tmp_path / "book.pdf"
    toc = [(1, f"Chapter {number}", number * 4) for number in range(1, 11)]
    _make_pdf(source, toc, pages=40)

    assert SourceOutline.from_source(source).title_count == 10


def test_a_bookmark_per_slide_with_its_own_name_is_kept(tmp_path: Path) -> None:
    names = ["Intro", "Goals", "Tides", "Moons", "Reefs", "Kelp"]
    names += ["Gulls", "Dunes", "Coves", "Buoys", "Piers", "Summary"]
    titles = [f"{number} {name}" for number, name in enumerate(names, start=1)]

    assert _one_per_page(tmp_path / "deck.pdf", titles).title_count == len(names)


def test_a_short_file_keeps_its_numbered_bookmarks(tmp_path: Path) -> None:
    witness = _one_per_page(tmp_path / "note.pdf", ["Part 1", "Part 2"])

    assert witness.title_count == 2


@pytest.mark.parametrize("name", ["memo.docx", "book.djvu", "notes.md"])
def test_witness_is_empty_for_a_source_without_an_outline_format(
    tmp_path: Path, name: str
) -> None:
    source = tmp_path / name
    source.write_bytes(b"content")

    assert SourceOutline.from_source(source).has_outline is False


def test_unreadable_pdf_yields_an_empty_witness_with_a_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    source = tmp_path / "broken.pdf"
    source.write_bytes(b"%PDF-1.4 not really a pdf")

    with caplog.at_level(logging.WARNING, logger="raw2md"):
        witness = SourceOutline.from_source(source)

    assert witness.has_outline is False
    assert "broken.pdf" in caplog.text


def test_lookup_ignores_markup_punctuation_and_case() -> None:
    # The same title in different typography; the words must match.
    witness = SourceOutline([(2, "3.1 Load Cases")])

    assert witness.level_for("**3.1. Load cases**") == 2
    assert witness.level_for("3.1 LOAD CASES") == 2


def test_a_title_repeated_at_one_level_keeps_it() -> None:
    witness = SourceOutline([(3, "Conclusions"), (3, "Conclusions")])

    assert witness.level_for("Conclusions") == 3


def test_a_title_the_outline_places_at_two_levels_states_nothing() -> None:
    # The two occurrences are indistinguishable, so no level is stated.
    witness = SourceOutline([(1, "Appendix"), (3, "Appendix")])

    assert witness.has_outline is False
    assert witness.level_for("Appendix") is None


def test_a_title_without_a_word_is_not_indexed() -> None:
    witness = SourceOutline([(1, "***"), (1, "   ")])

    assert witness.has_outline is False


def test_an_entry_below_the_first_level_is_dropped() -> None:
    witness = SourceOutline([(0, "Broken"), (1, "Real")])

    assert witness.level_for("Broken") is None
    assert witness.level_for("Real") == 1


def test_found_titles_counts_the_outline_titles_a_body_prints() -> None:
    witness = SourceOutline([(1, "Introduction"), (2, "Scope"), (3, "Summary")])

    assert witness.found_titles(["**Introduction**", "Other", "SUMMARY"]) == 2


def test_found_titles_counts_a_repeated_title_once() -> None:
    # A rubric printed on every page prints one title of the outline, not thirty.
    witness = SourceOutline([(3, "Specifications"), (3, "Design")])

    assert witness.found_titles(["Specifications"] * 30) == 1


def test_an_empty_witness_finds_no_titles() -> None:
    assert SourceOutline.empty().found_titles(["Introduction"]) == 0


def test_an_empty_witness_states_nothing() -> None:
    witness = SourceOutline.empty()

    assert witness.has_outline is False
    assert witness.title_count == 0
    assert witness.level_for("Introduction") is None
