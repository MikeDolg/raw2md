import math
from typing import Any

import pytest

from raw2md_engine.pdftext.pdf.pages import get_lines
from raw2md_engine.pdftext.schema import Bbox


def span(text: str, degrees: float, x: float) -> dict[str, Any]:
    return {
        "bbox": Bbox([x, 100, x + 10, 110]),
        "text": text,
        "rotation": math.radians(degrees),
    }


def texts(*spans: dict[str, Any]) -> list[list[str]]:
    return [[s["text"] for s in line["spans"]] for line in get_lines(list(spans))]


@pytest.mark.parametrize(
    ("first", "second"),
    [(0, 90), (0, 270), (90, 0), (90, 180), (180, 270), (350, 80)],
)
def test_quarter_turn_parts_a_line(first: float, second: float) -> None:
    assert texts(span("body", first, 0), span("label", second, 20)) == [
        ["body"],
        ["label"],
    ]


@pytest.mark.parametrize(
    ("first", "second"),
    [(0, 180), (90, 270), (0, 10), (355, 5), (2, 358), (90, 100)],
)
def test_half_turn_and_small_slant_keep_a_line(first: float, second: float) -> None:
    assert texts(span("body", first, 0), span("text", second, 20)) == [["body", "text"]]


def test_added_space_keeps_vertical_text_in_one_line() -> None:
    spans = [
        span("two", 90, 0),
        span(" ", 0, 10),
        span("words", 90, 20),
        span("\r\n", 0, 30),
    ]

    assert texts(*spans) == [["two", " ", "words", "\r\n"]]
