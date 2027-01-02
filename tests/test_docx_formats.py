"""Tests for the number formats of the chart labels."""

from __future__ import annotations

import pytest

from raw2md.engines.docx_formats import (
    axis_format,
    format_value,
    is_date,
    is_percent,
)


@pytest.mark.parametrize(
    ("value", "code", "text"),
    [
        (1234.5, "General", "1234.5"),
        (0.1 + 0.2, "General", "0.3"),
        (12345678901, "General", "12345678901"),
        (0.0000001, "General", "0.0000001"),
        (-0.0, "General", "0"),
        (2.5, "0", "3"),
        (1.005, "0.00", "1.01"),
        (3, "0.0#", "3.0"),
        (3.256, "0.0#", "3.26"),
        (7, "000", "007"),
        (0, "#", ""),
        (0.5, "#.0", ".5"),
        (1234567.891, "#,##0.0", "1,234,567.9"),
        (1234567, r"#\ ##0", "1 234 567"),
        (0.125, "0%", "13%"),
        (0.125, "0.0%", "12.5%"),
        (5, '0" kg"', "5 kg"),
        (5, r"0\ \k\g", "5 kg"),
        (5, "General\\ \\m", "5 m"),
        (1500, '"$"#,##0', "$1,500"),
        (1500, "[$\u20ac-407]#,##0", "\u20ac1,500"),
        (-1500, '"$"#,##0', "-$1,500"),
        (-5, "0;(0)", "(5)"),
        (-5, "0;0", "5"),
        # The label has no color, so the sign stays.
        (-5, "0;[Red]0", "-5"),
        (-5, "0;[Red](0)", "(5)"),
        (-0.2, "0", "0"),
        (0, '0;-0;"none"', "none"),
        (0, "0;-0;;@", ""),
        (-1234, '_-* #,##0_-;\\-* #,##0_-;_-* "-"??_-;_-@_-', "-1,234"),
        (0, '_-* #,##0_-;\\-* #,##0_-;_-* "-"??_-;_-@_-', "-"),
    ],
)
def test_number_codes(value: float, code: str, text: str) -> None:
    assert format_value(value, code) == text


@pytest.mark.parametrize(
    "code", ["0.00E+00", "# ?/?", "[>=1000]0", "0,", "@", "[h]:mm", '"open']
)
def test_unsupported_code_gives_the_plain_number(code: str) -> None:
    assert format_value(1234.5, code) == "1234.5"


@pytest.mark.parametrize(
    ("value", "code", "text"),
    [
        (45352, "dd.mm.yyyy", "01.03.2024"),
        (45352, "m/d/yy", "3/1/24"),
        (45352, "mmm yyyy", "Mar 2024"),
        (45352, "[$-409]d mmmm yyyy;@", "1 March 2024"),
        (45352, "dddd", "Friday"),
        (45352, "yyyy", "2024"),
        (45352.75, "dd.mm h:mm", "01.03 18:00"),
        (0.5, "hh:mm:ss", "12:00:00"),
        (1, "yyyy-mm-dd", "1900-01-01"),
        (59, "yyyy-mm-dd", "1900-02-28"),
        (61, "yyyy-mm-dd", "1900-03-01"),
        # A code outside the subset, or month names of another language.
        (45352, "mmmmm", "2024-03-01"),
        (45352, "[$-419]mmm yyyy", "2024-03-01"),
        (45352.75, "m/d/yy h:mm AM/PM", "2024-03-01 18:00:00"),
        # No date has such a number.
        (-5, "dd.mm.yyyy", "-5"),
        (1e12, "dd.mm.yyyy", "1000000000000"),
    ],
)
def test_date_codes(value: float, code: str, text: str) -> None:
    assert is_date(code)
    assert format_value(value, code) == text


def test_date_of_the_1904_calendar() -> None:
    assert format_value(0, "yyyy-mm-dd", date1904=True) == "1904-01-01"


@pytest.mark.parametrize("code", ["General", "0.00", '0" days"', "[Red]0", "[h]:mm"])
def test_number_code_is_no_date(code: str) -> None:
    assert not is_date(code)


def test_axis_format_follows_the_code() -> None:
    assert axis_format('"$"#,##0.0') == {
        "prefix": "$",
        "suffix": "",
        "group": ",",
        "scale": 1,
    }
    assert axis_format("0%")["scale"] == 100
    assert is_percent("0.0%")
    assert not is_percent('0"%"')
    assert axis_format("# ?/?") == axis_format("General")
