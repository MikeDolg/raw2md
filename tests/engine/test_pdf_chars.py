"""The characters of a text layer: joined UTF-16 halves and even frames."""

from __future__ import annotations

from pathlib import Path
from types import ModuleType
from typing import Any

import pypdfium2 as pdfium
import pytest
from fpdf import FPDF

from ._helpers import Loader

_HEIGHT = 100.0
# Invented math letters above U+FFFF and their UTF-16 halves.
_THETA = "\U0001d703"
_ALPHA = "\U0001d6fc"
_HIGH = 0xD835
_THETA_LOW = 0xDF03
_ALPHA_LOW = 0xDEFC


class _TextPage:
    """A text page of code units, one box of width 5 for each, left to right."""

    def __init__(self, codes: list[int]) -> None:
        self.codes = codes

    def count_chars(self) -> int:
        return len(self.codes)

    def get_charbox(self, index: int, loose: bool) -> tuple[float, ...]:
        del loose
        return (10.0 * index, 20.0, 10.0 * index + 5.0, 30.0)


def _read(
    engine: Loader, monkeypatch: pytest.MonkeyPatch, codes: list[int]
) -> list[dict[str, Any]]:
    chars: ModuleType = engine("pdftext.pdf.chars")
    raw = chars.pdfium_c
    monkeypatch.setattr(raw, "FPDFText_GetUnicode", lambda page, i: page.codes[i])
    monkeypatch.setattr(raw, "FPDFText_GetCharAngle", lambda page, i: 0.0)
    monkeypatch.setattr(raw, "FPDFText_GetFontSize", lambda page, i: 10.0)
    monkeypatch.setattr(raw, "FPDFText_GetFontWeight", lambda page, i: 400)
    monkeypatch.setattr(raw, "FPDFText_GetTextObject", lambda page, i: None)
    monkeypatch.setattr(chars, "get_fontname", lambda page, i: ("Invented", 0))
    result: list[dict[str, Any]] = chars.get_chars(
        _TextPage(codes), [0.0, 0.0, 200.0, _HEIGHT], 0
    )
    return result


def _texts(chars: list[dict[str, Any]]) -> list[tuple[str, int]]:
    return [(c["char"], c["char_idx"]) for c in chars]


def test_a_pair_becomes_one_character_with_both_boxes(
    engine: Loader, monkeypatch: pytest.MonkeyPatch
) -> None:
    chars = _read(engine, monkeypatch, [ord("a"), _HIGH, _THETA_LOW, ord("b")])

    assert _texts(chars) == [("a", 0), (_THETA, 1), ("b", 3)]
    assert list(chars[1]["bbox"].bbox) == [10.0, 70.0, 25.0, 80.0]


@pytest.mark.parametrize(
    ("text", "expected"),
    [("a\u00ad\r\nb", "a-\r\nb"), ("a\u00ad", "a-"), ("a\u00adb", "a\u00adb")],
)
def test_a_soft_hyphen_is_printed_at_the_end_of_a_row_alone(
    engine: Loader, monkeypatch: pytest.MonkeyPatch, text: str, expected: str
) -> None:
    chars = _read(engine, monkeypatch, [ord(char) for char in text])

    assert "".join(c["char"] for c in chars) == expected


def test_two_pairs_in_a_row(engine: Loader, monkeypatch: pytest.MonkeyPatch) -> None:
    chars = _read(engine, monkeypatch, [_HIGH, _THETA_LOW, _HIGH, _ALPHA_LOW])

    assert _texts(chars) == [(_THETA, 0), (_ALPHA, 2)]


def test_a_pair_at_the_end_of_a_page(
    engine: Loader, monkeypatch: pytest.MonkeyPatch
) -> None:
    chars = _read(engine, monkeypatch, [ord("a"), _HIGH, _THETA_LOW])

    assert _texts(chars) == [("a", 0), (_THETA, 1)]


@pytest.mark.parametrize(
    "codes",
    [
        [ord("a"), _HIGH],
        [_HIGH, ord("a")],
        [_THETA_LOW, ord("a")],
        [_THETA_LOW, _HIGH],
    ],
)
def test_a_lone_half_stays_alone_and_the_text_cleanup_drops_it(
    engine: Loader, monkeypatch: pytest.MonkeyPatch, codes: list[int]
) -> None:
    chars = _read(engine, monkeypatch, codes)
    cleanup = engine("pdftext.postprocessing").postprocess_text

    assert _texts(chars) == [(chr(code), i) for i, code in enumerate(codes)]
    assert cleanup("".join(c["char"] for c in chars)) in ("", "a")


def test_fonts_of_one_size_on_one_row_get_even_boxes(
    engine: Loader, tmp_path: Path
) -> None:
    pdf = FPDF(unit="pt", format=(200, 100))
    pdf.add_page()
    pdf.set_font("zapfdingbats", size=10)
    pdf.text(20, 50, "n")
    pdf.set_font("helvetica", size=10)
    pdf.text(40, 50, "x")
    path = tmp_path / "fonts.pdf"
    pdf.output(str(path))
    document = pdfium.PdfDocument(path)

    chars = engine("pdftext.pdf.chars").get_chars(
        document[0].get_textpage(), [0.0, 0.0, 200.0, 100.0], 0
    )
    document.close()
    bullet, letter = chars[0], chars[-1]

    assert letter["char"] == "x"
    assert bullet["bbox"].height == pytest.approx(10, abs=0.01)
    assert letter["bbox"].height == pytest.approx(10, abs=0.01)
    assert bullet["bbox"].y_start == pytest.approx(letter["bbox"].y_start, abs=0.5)
    # The frame of PDFium follows the font, and the line keeps it.
    assert letter["frame"].height > bullet["frame"].height + 1
    (line,) = engine("marker.providers.pdf").PdfProvider(str(path)).page_lines[0]
    assert line.line.polygon.height == pytest.approx(10, abs=0.5)
    assert line.frame.height > 11
