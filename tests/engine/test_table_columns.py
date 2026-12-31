"""The values of table columns with a narrow gap land in their own cells.

A text line that crosses cells stays whole: it is often a header that spans
columns the table model did not merge.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pypdfium2 as pdfium
import pytest
from fpdf import FPDF

from ._helpers import Loader

# A4 in points, rendered at the resolution of the table images.
_PAGE_WIDTH, _PAGE_HEIGHT = 595.28, 841.89
_SCALE = 192 / 72
_IMAGE_SIZE = [round(_PAGE_WIDTH * _SCALE), round(_PAGE_HEIGHT * _SCALE)]
_FONT_SIZE = 10
_ROWS = [["1,001.0", "2,001.1", "3,001.2"], ["4,001.3", "5,001.4", "6,001.5"]]
_HEADER = [["Outer", "ring", "size"]]


def _table_pdf(
    path: Path, gap: float, rows: list[list[str]] = _ROWS
) -> list[list[float]]:
    """Write a table without rules and return the cell boxes on the image."""
    pdf = FPDF(unit="pt", format="A4")
    pdf.add_page()
    pdf.set_font("helvetica", size=_FONT_SIZE)
    cells = []
    for row, values in enumerate(rows):
        x, y = 100.0, 100.0 + row * 14
        for value in values:
            pdf.text(x, y, value)
            width = pdf.get_string_width(value)
            box = [x - gap / 2, y - 12, x + width + gap / 2, y + 2]
            cells.append([v * _SCALE for v in box])
            x += width + gap
    pdf.output(str(path))
    return cells


def _cell_texts(
    engine: Loader,
    path: Path,
    cells: list[list[float]],
    image_size: list[int] = _IMAGE_SIZE,
) -> list[str]:
    table_text = engine("pdftext.extraction").table_output(
        str(path),
        [{"tables": [[0, 0, *image_size]], "img_size": image_size}],
    )[0][0]
    table = SimpleNamespace(
        cells=[SimpleNamespace(bbox=c, text_lines=None) for c in cells]
    )
    processor = engine("marker.processors.table").TableProcessor
    processor.assign_text_to_cells(
        object.__new__(processor),
        [table],
        [{"ocr_block": False, "table_text_lines": table_text}],
    )
    return [
        " ".join(t["text"].strip() for t in c.text_lines or []) for c in table.cells
    ]


@pytest.mark.parametrize("gap", [3.0, 12.0])
def test_each_value_lands_in_its_cell(
    engine: Loader, tmp_path: Path, gap: float
) -> None:
    path = tmp_path / "table.pdf"
    cells = _table_pdf(path, gap)
    assert _cell_texts(engine, path, cells) == [v for row in _ROWS for v in row]


@pytest.mark.parametrize("rotation", [90, 180, 270])
@pytest.mark.parametrize("gap", [3.0, 12.0])
def test_a_rotated_page_gives_the_same_cells(
    engine: Loader, tmp_path: Path, gap: float, rotation: int
) -> None:
    rows = [[f"{r},00{c}.{r}" for c in range(1, 4)] for r in range(1, 7)]
    path = tmp_path / "table.pdf"
    cells = _table_pdf(path, gap, rows)
    document = pdfium.PdfDocument(path)
    document[0].set_rotation(rotation)
    document.save(tmp_path / "rotated.pdf")
    document.close()
    bbox = engine("pdftext.schema").Bbox
    turned = [bbox(c).rotate(*_IMAGE_SIZE, rotation).bbox for c in cells]
    image_size = _IMAGE_SIZE if rotation == 180 else _IMAGE_SIZE[::-1]

    texts = _cell_texts(engine, tmp_path / "rotated.pdf", turned, image_size)

    assert texts == [v for row in rows for v in row]


def _loose_table_pdf(
    path: Path, rows: list[list[str]], rotation: int
) -> tuple[list[list[float]], list[int]]:
    """Write a turned page of letter-spaced words; return its cells and size.

    One text object holds a row with real spaces, so the layer adds none. The
    letter gap is over the default threshold and under the column gap. The
    wider spacing of a title lifts the threshold of the page over it.
    """
    width, height, spacing, jump = 200, 300, 3.0, 6.0
    pdf = FPDF(unit="pt", format=(width, height))
    pdf.add_page()
    pdf.set_font("helvetica", size=_FONT_SIZE)
    assert pdf.current_font is not None
    boxes = []
    for row, words in enumerate(rows):
        x, y = 20.0, 30.0 + row * 14
        # A negative number of a TJ array moves the next word to the right.
        shift = -round(jump * 1000 / _FONT_SIZE)
        run = f" ) {shift} (".join(words)
        pdf._out(
            f"BT /F{pdf.current_font.i} {_FONT_SIZE} Tf {spacing} Tc "
            f"{x} {height - y} Td [({run})] TJ ET"
        )
        for word in words:
            end = x + pdf.get_string_width(word) + spacing * (len(word) - 1)
            boxes.append([x - 2, y - 10, end + 2, y + 3])
            x += pdf.get_string_width(f"{word} ") + spacing * (len(word) + 1) + jump
    pdf.set_char_spacing(spacing + 2)
    for row in range(4):
        pdf.text(20, 200 + row * 14, "SPARE PARTS LIST")
    document = pdfium.PdfDocument(bytes(pdf.output()))
    document[0].set_rotation(rotation)
    document.save(path)
    document.close()
    image_size = [round(width * _SCALE), round(height * _SCALE)]
    return [[v * _SCALE for v in box] for box in boxes], image_size


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_loose_words_of_a_turned_table_keep_their_columns(
    engine: Loader, tmp_path: Path, rotation: int
) -> None:
    rows = [["brass", "gasket", "valve"], ["steel", "washer", "spindle"]] * 4
    path = tmp_path / "table.pdf"
    cells, image_size = _loose_table_pdf(path, rows, rotation)
    bbox = engine("pdftext.schema").Bbox
    turned = [bbox(c).rotate(*image_size, rotation).bbox for c in cells]
    if rotation in (90, 270):
        image_size = image_size[::-1]

    texts = _cell_texts(engine, path, turned, image_size)

    assert texts == [v for row in rows for v in row]


def test_run_inside_one_cell_stays_whole(engine: Loader, tmp_path: Path) -> None:
    path = tmp_path / "table.pdf"
    cells = _table_pdf(path, 3.0)
    rows = [
        [
            min(c[0] for c in cells[i : i + 3]),
            cells[i][1],
            max(c[2] for c in cells[i : i + 3]),
            cells[i][3],
        ]
        for i in (0, 3)
    ]
    assert _cell_texts(engine, path, rows) == [" ".join(row) for row in _ROWS]


def test_text_across_cells_stays_whole(engine: Loader, tmp_path: Path) -> None:
    path = tmp_path / "table.pdf"
    cells = _table_pdf(path, 3.0, _HEADER)
    texts = _cell_texts(engine, path, cells)
    assert sorted(texts) == ["", "", "Outer ring size"]


def _page(engine: Loader, rotation: int, gap: float) -> dict[str, Any]:
    """One line of 5 x 10 characters that runs as the page rotation turns it."""
    bbox = engine("pdftext.schema").Bbox
    width, height = 4000, 6000
    if rotation in (90, 270):
        width, height = height, width
    chars = []
    for i in range(150):
        start = 50.0 + i * (5.0 + gap)
        box = bbox([start, 100.0, start + 5.0, 110.0])
        chars.append({"char": "8", "bbox": box.rotate(4000, 6000, rotation)})
    span = {"chars": chars}
    return {
        "blocks": [{"lines": [{"spans": [span]}]}],
        "rotation": rotation,
        "width": width,
        "height": height,
    }


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_gap_threshold_measures_the_gap_along_the_line(
    engine: Loader, rotation: int
) -> None:
    tables = engine("pdftext.tables")
    threshold = tables.get_dynamic_gap_thresh(_page(engine, rotation, 9.0))
    assert threshold == pytest.approx(9.0 / 4000)


def test_a_character_of_a_cell_keeps_its_font(engine: Loader, tmp_path: Path) -> None:
    path = tmp_path / "fonts.pdf"
    pdf = FPDF(unit="pt", format="A4")
    pdf.add_page()
    pdf.set_font("helvetica", size=_FONT_SIZE)
    pdf.text(100, 100, "Angle")
    pdf.set_font("times", size=_FONT_SIZE)
    pdf.text(100 + pdf.get_string_width("Angle  "), 100, "k")
    pdf.output(str(path))

    lines = engine("pdftext.extraction").table_output(
        str(path),
        [{"tables": [[0, 0, *_IMAGE_SIZE]], "img_size": _IMAGE_SIZE}],
    )[0][0]

    fonts = {
        char["char"]: char["font"]
        for line in lines
        for char in line["chars"]
        if char["char"].strip()
    }
    assert fonts == dict.fromkeys("Angle", "Helvetica") | {"k": "Times-Roman"}


def test_pieces_of_a_run_keep_their_characters(engine: Loader) -> None:
    chars = [
        {"char": char, "bbox": [10 * i, 0, 10 * i + 8, 10], "font": "Invented"}
        for i, char in enumerate("12 34")
    ]
    split = engine("marker.processors.table").TableProcessor.split_text_line_at_cells

    pieces = split(
        {"text": "12 34", "bbox": [0, 0, 48, 10], "chars": chars},
        [[0, 0, 25, 10], [25, 0, 50, 10]],
    )

    assert [piece["chars"] for piece in pieces] == [chars[:2], chars[3:]]
