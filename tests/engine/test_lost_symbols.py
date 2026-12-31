"""The provider keeps the places of the symbols that the layer has as codes."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fpdf import FPDF

from ._helpers import Loader

_LEFT, _BASELINE = 100.0, 200.0


def _provider(engine: Loader, path: Path, text: str) -> Any:
    """Read a page with this text line; `#` stands for the code U+0003."""
    pdf = FPDF(unit="pt", format="A4")
    pdf.set_compression(False)
    pdf.add_page()
    pdf.set_font("helvetica", size=12)
    pdf.text(_LEFT, _BASELINE, text)
    data = bytes(pdf.output())
    path.write_bytes(data.replace(text.encode(), text.replace("#", "\x03").encode()))
    return engine("marker.providers.pdf").PdfProvider(str(path))


def test_symbol_as_a_code_leaves_its_place(engine: Loader, tmp_path: Path) -> None:
    provider = _provider(engine, tmp_path / "a.pdf", "The beam turns by 90# a layer")

    (line,) = provider.page_lines[0]
    assert "".join(span.text for span in line.spans) == "The beam turns by 90 a layer"
    ((x0, y0, x1, y1),) = provider.lost_symbols[0]
    assert _LEFT < x0 < x1 < _LEFT + 150
    assert _BASELINE - 12 < y0 < y1 < _BASELINE + 6


@pytest.mark.parametrize(
    ("text", "count"),
    [
        ("A sound line without a code", 0),
        ("A seal of per#uoro rubber", 0),
        ("A cold #exible seal", 0),
        ("A flat sni# valve", 0),
        ("The ratio a#b of the pump", 1),
        ("The list #3# of the pump", 2),
    ],
)
def test_code_inside_a_word_is_a_ligature(
    engine: Loader, tmp_path: Path, text: str, count: int
) -> None:
    provider = _provider(engine, tmp_path / "a.pdf", text)

    assert len(provider.lost_symbols[0]) == count


@pytest.mark.parametrize("code", ["\x02", "\t", "\n", "\r"])
def test_hyphen_mark_and_white_space_are_text(engine: Loader, code: str) -> None:
    chars = [{"char": char} for char in f"12{code}34"]

    assert engine("pdftext.postprocessing").lost_symbol_boxes(chars) == []
