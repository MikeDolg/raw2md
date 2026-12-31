import math
from typing import Any

import pytest

from ._helpers import Loader


def span(text: str, degrees: float, x: float) -> dict[str, Any]:
    return {"text": text, "rotation": math.radians(degrees), "x": x}


def texts(engine: Loader, *spans: dict[str, Any]) -> list[list[str]]:
    bbox = engine("pdftext.schema").Bbox
    boxed = [{**s, "bbox": bbox([s["x"], 100, s["x"] + 10, 110])} for s in spans]
    lines = engine("pdftext.pdf.pages").get_lines(boxed)
    return [[s["text"] for s in line["spans"]] for line in lines]


@pytest.mark.parametrize(
    ("first", "second"),
    [(0, 90), (0, 270), (90, 0), (90, 180), (180, 270), (350, 80)],
)
def test_quarter_turn_parts_a_line(engine: Loader, first: float, second: float) -> None:
    assert texts(engine, span("body", first, 0), span("label", second, 20)) == [
        ["body"],
        ["label"],
    ]


@pytest.mark.parametrize(
    ("first", "second"),
    [(0, 180), (90, 270), (0, 10), (355, 5), (2, 358), (90, 100)],
)
def test_half_turn_and_small_slant_keep_a_line(
    engine: Loader, first: float, second: float
) -> None:
    spans = span("body", first, 0), span("text", second, 20)

    assert texts(engine, *spans) == [["body", "text"]]


def test_added_space_keeps_vertical_text_in_one_line(engine: Loader) -> None:
    spans = [
        span("two", 90, 0),
        span(" ", 0, 10),
        span("words", 90, 20),
        span("\r\n", 0, 30),
    ]

    assert texts(engine, *spans) == [["two", " ", "words", "\r\n"]]


@pytest.mark.parametrize(
    ("degrees", "page_rotation", "sideways"),
    [(0, 0, False), (0, 180, False), (0, 90, True), (0, 270, True), (90, 90, False)],
)
def test_sideways_font_frames(
    engine: Loader, degrees: float, page_rotation: int, sideways: bool
) -> None:
    extraction = engine("pdftext.extraction")
    spans = [span(" ", 0, 0), span("text", degrees, 10)]

    assert extraction._is_sideways(spans, page_rotation) is sideways
