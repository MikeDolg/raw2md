"""Tests for the rows of a table that a layout box left as lines of text."""

from __future__ import annotations

from raw2md.cleaner import CleanOptions, clean, clean_in_place
from raw2md.cleaning import absorb_rows_left_as_text
from raw2md.mdtext.zones import segments
from raw2md.source_text import SourceText

_TABLE = (
    "| K1001-50 | ABC | 50±5 | grey | -30 | +120 |               |\n"
    "|----------|-----|------|------|-----|------|---------------|\n"
    "| K1002-60 | ABC | 60±5 | blue | -30 | +120 | • basic grade |\n"
)

_ROWS = [
    "K1003-70 ABC 70±5 grey -30 +120",
    "K1004-80 ABC 80±5 blue -30 +120 • for warm water",
]

# The page prints each row on one line, as a text layer gives it.
_PAGE = SourceText(["\n".join(["Compound list", *_ROWS, "Further notes follow."])])


def _absorbed(text: str, source: SourceText = _PAGE) -> str:
    seg_list = absorb_rows_left_as_text(segments(text), source)
    return "".join(f"{line}\n" for line, _ in seg_list)


def _text(*lines: str) -> str:
    return _TABLE + "\n" + "".join(f"{line}\n\n" for line in lines)


def test_the_lines_under_a_table_go_back_as_its_rows() -> None:
    assert _absorbed(_text(*_ROWS)) == _TABLE + (
        "| K1003-70 | ABC | 70±5 | grey | -30 | +120 |  |\n"
        "| K1004-80 | ABC | 80±5 | blue | -30 | +120 | • for warm water |\n\n"
    )


def test_the_whole_clean_lays_the_rows_out_with_the_table() -> None:
    cleaned = clean_in_place(_text(*_ROWS), CleanOptions(source_text=_PAGE))
    assert cleaned == (
        "| K1001-50 | ABC | 50±5 | grey | -30 | +120 |                  |\n"
        "|----------|-----|------|------|-----|------|------------------|\n"
        "| K1002-60 | ABC | 60±5 | blue | -30 | +120 | • basic grade    |\n"
        "| K1003-70 | ABC | 70±5 | grey | -30 | +120 |                  |\n"
        "| K1004-80 | ABC | 80±5 | blue | -30 | +120 | • for warm water |\n"
    )


def test_a_title_header_does_not_witness_the_column_forms() -> None:
    table = (
        "| Code | Base | Hardness | Colour | Low | High |\n"
        "|------|------|----------|--------|-----|------|\n"
        "| K1001-50 | ABC | 50±5 | grey | -30 | +120 |\n"
        "| K1002-60 | ABC | 60±5 | blue | -30 | +120 |\n"
    )
    source = SourceText([_ROWS[0]])
    assert _absorbed(table + "\n" + _ROWS[0] + "\n", source) == (
        table + "| K1003-70 | ABC | 70±5 | grey | -30 | +120 |\n"
    )


def test_without_a_text_layer_nothing_moves() -> None:
    text = _text(*_ROWS)
    assert _absorbed(text, SourceText.empty()) == text


def test_a_line_the_source_wraps_is_not_a_row() -> None:
    wrapped = SourceText(["K1003-70 ABC 70±5\ngrey -30 +120"])
    text = _text(_ROWS[0])
    assert _absorbed(text, wrapped) == text


def test_a_word_off_its_column_form_stops_the_rows() -> None:
    line = "Grade ABC 70±5 grey -30 +120"
    text = _text(line, _ROWS[1])
    source = SourceText(["\n".join([line, _ROWS[1]])])
    assert _absorbed(text, source) == text


def test_the_rows_end_at_the_first_line_that_is_none() -> None:
    text = _text(_ROWS[0], "Further notes follow.", _ROWS[1])
    assert _absorbed(text) == _TABLE + (
        "| K1003-70 | ABC | 70±5 | grey | -30 | +120 |  |\n"
        "\nFurther notes follow.\n\n" + _ROWS[1] + "\n\n"
    )


def test_a_line_too_long_for_a_table_without_a_free_column_stays() -> None:
    table = (
        "| K1001-50 | ABC | 50±5 | grey | -30 | +120 |\n"
        "|----------|-----|------|------|-----|------|\n"
        "| K1002-60 | ABC | 60±5 | blue | -30 | +120 |\n"
    )
    text = table + "\n" + _ROWS[1] + "\n"
    assert _absorbed(text) == text


def test_a_table_of_two_columns_takes_no_text_row() -> None:
    table = "| 11 | 2.5 |\n|----|-----|\n| 12 | 3.5 |\n"
    source = SourceText(["13 4.5"])
    text = table + "\n13 4.5\n"
    assert _absorbed(text, source) == text


def test_a_table_of_words_takes_no_text_row() -> None:
    table = (
        "| alpha | beta | gamma |\n|-------|------|-------|\n| delta | eta | theta |\n"
    )
    source = SourceText(["Then it ends."])
    text = table + "\nThen it ends.\n"
    assert _absorbed(text, source) == text


def test_a_list_item_or_heading_is_not_a_row() -> None:
    for line in (f"- {_ROWS[0]}", f"## {_ROWS[0]}"):
        text = _text(line)
        assert _absorbed(text) == text


def test_a_pipe_in_a_recovered_row_is_escaped() -> None:
    row = "K1003-70 ABC 70±5 grey -30 +120 `a|b`"
    page = SourceText(["\n".join([row, "Further notes follow."])])
    assert _absorbed(_text(row), page).endswith("| `a\\|b` |\n\n")


def test_absorbing_text_rows_is_idempotent() -> None:
    options = CleanOptions(source_text=_PAGE)
    once = clean(_text(*_ROWS), options)
    assert clean(once, options) == once
