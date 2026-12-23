"""The re-read of the cells of a table that keeps its text layer.

The table stays on the grid and the values of its layer. In a scan table only
a cell whose layer looks like a formula goes to the recognition model, and the
reading replaces the cell only when it holds a formula. In any other table
only a cell with a font of wrong letters goes there.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image, ImageDraw

from ._helpers import Loader

_SIZE = (400, 200)
_COMMON = {"a"}
# The left edge of the text of each cell, in reading order, in a grid of two
# rows and two columns.
_CELLS = [(20, 40), (220, 40), (20, 140), (220, 140)]


class _Model:
    """Returns the raw readings in the order of the polygons."""

    def __init__(self, engine: Loader, readings: list[str], cut: bool) -> None:
        self.schema = engine("surya.recognition.schema")
        self.readings = iter(readings)
        self.cut = cut
        self.polygons: list[list[Any]] = []
        self.disable_tqdm = False

    def __call__(self, **kwargs: Any) -> list[Any]:
        self.polygons = kwargs["polygons"]
        return [
            self.schema.OCRResult(
                text_lines=[
                    self.schema.TextLine(
                        text=next(self.readings),
                        polygon=[[0.0, 0.0], [9.0, 0.0], [9.0, 9.0], [0.0, 9.0]],
                        chars=[],
                        cut=self.cut,
                    )
                    for _ in polygons
                ],
                image_bbox=[0, 0, *_SIZE],
            )
            for polygons in self.polygons
        ]


class _Table:
    """A table of two rows and two columns with one layer line in each cell."""

    def __init__(self, engine: Loader, texts: list[str], width: int = 60) -> None:
        self.engine = engine
        schema = engine("surya.table_rec.schema")
        self.image = Image.new("RGB", _SIZE, "white")
        draw = ImageDraw.Draw(self.image)
        self.cells = []
        for index, (text, (x, y)) in enumerate(zip(texts, _CELLS, strict=True)):
            # Strokes of a value: a crop without ink is not read.
            for stroke in range(x, x + width, 8):
                draw.line([(stroke, y), (stroke, y + 20)], fill="black", width=2)
            row, col = divmod(index, 2)
            left, top = 200 * col, 100 * row
            self.cells.append(
                schema.TableCell(
                    polygon=[
                        [left, top],
                        [left + 200, top],
                        [left + 200, top + 100],
                        [left, top + 100],
                    ],
                    row_id=row,
                    col_id=col,
                    rowspan=1,
                    colspan=1,
                    within_row_id=col,
                    cell_id=index,
                    is_header=False,
                    text_lines=[{"text": text, "bbox": [x, y, x + width, y + 20]}],
                )
            )

    def run(
        self,
        readings: list[str],
        *,
        cut: bool = False,
        config: dict[str, Any] | None = None,
        **data: Any,
    ) -> _Model:
        model = _Model(self.engine, readings, cut)
        processor = self.engine("marker.processors.table").TableProcessor(
            model, None, None, config
        )
        table_data = {
            "table_image": self.image,
            "ocr_block": False,
            "common_letters": _COMMON,
            "misread_fonts": set(),
            **data,
        }
        tables = [SimpleNamespace(cells=self.cells)]
        readings = processor.reread_cells(tables, [table_data])
        processor.finalize_cells(tables, [set()], readings)
        self.cells = tables[0].cells
        return model

    def texts(self) -> list[list[str]]:
        return [[line["text"] for line in cell.text_lines] for cell in self.cells]


_LAYER = ["Load", "^-1 value", "12,5", "0,85"]


def test_only_the_formula_cell_is_read(engine: Loader) -> None:
    table = _Table(engine, _LAYER)

    model = table.run(["\\(\\sigma_{-1}\\) value"])

    assert [len(polygons) for polygons in model.polygons] == [1]
    assert table.texts() == [
        ["Load"],
        ["<math>\\sigma_{-1}</math> value"],
        ["12,5"],
        ["0,85"],
    ]


@pytest.mark.parametrize(
    "reading",
    ["minus one value", "", "\\(x\\) and ^ again"],
    ids=["no-formula", "empty", "mark-outside-math"],
)
def test_refused_reading_keeps_the_layer_of_the_cell(
    engine: Loader, reading: str
) -> None:
    table = _Table(engine, _LAYER)

    table.run([reading])

    assert table.texts() == [[text] for text in _LAYER]


def test_reading_cut_at_the_token_limit_keeps_the_cell(engine: Loader) -> None:
    table = _Table(engine, _LAYER)

    table.run(["\\(\\sigma_{-1}\\) value"], cut=True)

    assert table.texts() == [[text] for text in _LAYER]


def test_crop_reaches_the_end_of_a_line_over_the_edge(engine: Loader) -> None:
    table = _Table(engine, ["S = 121,8", "", "12,5", "0,85"], width=195)

    model = table.run(["\\(S=121,8\\)"])

    # The line ends at x = 215 and its cell at x = 200.
    assert model.polygons == [[[[0, 0], [215, 0], [215, 100], [0, 100]]]]
    assert table.cells[0].bbox == [0, 0, 200, 100]
    # The cell text drops the tags of a formula without LaTeX.
    assert table.texts()[0] == ["S=121,8"]


def test_crop_stays_inside_the_image(engine: Loader) -> None:
    table = _Table(engine, ["Load", "S = 121,8", "12,5", "0,85"], width=195)

    model = table.run(["\\(S=121,8\\)"])

    assert model.polygons == [[[[200, 0], [400, 0], [400, 100], [200, 100]]]]


@pytest.mark.parametrize(
    "data",
    [{"common_letters": None}, {"ocr_block": True}, {"config": {"disable_ocr": True}}],
    ids=["not-a-scan-layer", "read-by-the-model", "ocr-disabled"],
)
def test_table_that_no_rule_covers_goes_nowhere(
    engine: Loader, data: dict[str, Any]
) -> None:
    table = _Table(engine, _LAYER)

    model = table.run([], **data)

    assert model.polygons == []
    assert table.texts() == [[text] for text in _LAYER]


def test_cell_without_text_is_not_read(engine: Loader) -> None:
    table = _Table(engine, ["Load", "Speed", "12,5", "0,85"])
    table.cells[1].text_lines = None

    model = table.run([])

    assert model.polygons == []


def _two_value_rows(engine: Loader, texts: list[str]) -> _Table:
    """A table whose every cell holds two values, so its rows split."""
    table = _Table(engine, texts)
    for cell in table.cells:
        line = cell.text_lines[0]
        x0, y0, x1, y1 = line["bbox"]
        below = {"text": "7,5", "bbox": [x0, y0 + 40, x1, y1 + 40]}
        cell.text_lines = [line, below]
    return table


@pytest.mark.parametrize(
    ("reading", "expected"),
    [
        ("\\(x^2\\)<br>\\(y^2\\)", [["<math>x^2</math>"], ["<math>y^2</math>"]]),
        ("\\(x^2 y^2\\)", [["^-1"], ["7,5"]]),
    ],
    ids=["line-for-line", "another-line-count"],
)
def test_reading_does_not_change_the_split_of_the_rows(
    engine: Loader, reading: str, expected: list[list[str]]
) -> None:
    table = _two_value_rows(engine, ["Load", "^-1", "12,5", "0,85"])

    table.run([reading])

    assert [(c.row_id, c.col_id) for c in table.cells] == [
        (row, col) for row in range(4) for col in range(2)
    ]
    assert [table.texts()[1], table.texts()[3]] == expected


def test_wrapped_reading_does_not_split_a_row(engine: Loader) -> None:
    table = _Table(engine, ["x^1", "^-1", "12,5", "0,85"])

    table.run(["\\(x^1\\)<br>a", "\\(y^1\\)<br>b"])

    assert len(table.cells) == 4
    assert table.texts()[:2] == [["<math>x^1</math>", "a"], ["<math>y^1</math>", "b"]]


class _GridModel:
    """Gives each table image a grid of one cell."""

    def __init__(self, engine: Loader) -> None:
        self.schema = engine("surya.table_rec.schema")
        self.grid = engine("surya.table_rec.grid")
        self.disable_tqdm = False

    def __call__(self, images: list[Image.Image], batch_size: int | None) -> list[Any]:
        return [
            self.grid.build_grid(
                [
                    self.schema.TableDetection(
                        label=label, score=0.9, bbox=[0.0, 0.0, *image.size]
                    )
                    for label in ("table row", "table column")
                ],
                image.size,
            )
            for image in images
        ]


def test_the_rule_covers_the_tables_of_a_page_with_common_letters(
    engine: Loader, monkeypatch: pytest.MonkeyPatch
) -> None:
    polygon = engine("marker.schema.polygon").PolygonBox
    types = engine("marker.schema").BlockTypes
    image = Image.new("RGB", (600, 800), "white")
    page = engine("marker.schema.groups.page").PageGroup(
        polygon=polygon.from_bbox([0.0, 0.0, 600.0, 800.0]),
        page_id=0,
        text_extraction_method="pdftext",
        highres_image=image,
        common_letters=_COMMON,
    )
    for name, top in (("Table", 100.0), ("TableOfContents", 300.0)):
        block_class = engine("marker.schema.registry").get_block_class(
            getattr(types, name)
        )
        box = polygon.from_bbox([50.0, top, 550.0, top + 100.0])
        page.add_structure(page.add_full_block(block_class(polygon=box, page_id=0)))
        for x in range(100, 160, 8):
            ImageDraw.Draw(image).line([(x, top + 40), (x, top + 60)], fill="black")
    document = engine("marker.schema.document").Document(
        filepath="invented.pdf", pages=[page]
    )

    def layer(_path: str, inputs: list[dict[str, Any]], **_: Any) -> list[Any]:
        line = {"text": "S = VT", "bbox": [50.0, 40.0, 110.0, 60.0]}
        return [[[dict(line)] for _ in page_input["tables"]] for page_input in inputs]

    module = engine("marker.processors.table")
    monkeypatch.setattr(module, "table_output", layer)
    model = _Model(engine, ["\\(S=VT\\)"], cut=False)
    processor = module.TableProcessor(
        model, _GridModel(engine), lambda images, batch_size: [], {}
    )
    # Without a table to read whole, the last call to the model holds no image.
    monkeypatch.setattr(processor, "assign_ocr_lines", lambda tables, blocks: None)

    processor(document)

    cells = page.contained_blocks(document, [types.TableCell])
    assert [cell.text_lines for cell in cells] == [
        # The cell text drops the tags of a formula without LaTeX.
        ["S=VT"],
        ["S = VT"],
    ]


_SYMBOL = "Invented-Symbol"


def _symbol_table(engine: Loader) -> _Table:
    """A table whose second cell gives a Greek letter as a Latin one."""
    table = _Table(engine, ["Angle", "a, deg", "12,5", "0,85"])
    for cell in table.cells:
        for line in cell.text_lines:
            line["chars"] = [
                {"char": char, "font": _SYMBOL if char == "a" else "Invented"}
                for char in line["text"]
            ]
    return table


def _run_symbols(table: _Table, reading: str, **data: Any) -> _Model:
    fonts = {"common_letters": None, "misread_fonts": {_SYMBOL}}
    return table.run([reading], **{**fonts, **data})


@pytest.mark.parametrize(
    ("reading", "text"),
    [
        (chr(0x03B1) + ", deg", chr(0x03B1) + ", deg"),
        ("\\(\\alpha_{0}\\), deg", "<math>\\alpha_{0}</math>, deg"),
    ],
    ids=["no-formula", "formula"],
)
def test_only_the_cell_of_a_misread_font_is_read(
    engine: Loader, reading: str, text: str
) -> None:
    table = _symbol_table(engine)

    model = _run_symbols(table, reading)

    assert [len(polygons) for polygons in model.polygons] == [1]
    assert table.texts() == [["Angle"], [text], ["12,5"], ["0,85"]]


@pytest.mark.parametrize("reading", ["", "...", "^ again"])
def test_refused_reading_keeps_the_cell_of_a_misread_font(
    engine: Loader, reading: str
) -> None:
    table = _symbol_table(engine)

    _run_symbols(table, reading)

    assert table.texts()[1] == ["a, deg"]


@pytest.mark.parametrize(
    "data",
    [
        {"misread_fonts": set()},
        {"misread_fonts": {"Another"}},
        {"ocr_block": True},
        {"config": {"disable_ocr": True}},
    ],
    ids=["sound-fonts", "font-of-other-pages", "read-by-the-model", "ocr-disabled"],
)
def test_cells_without_a_misread_font_go_nowhere(
    engine: Loader, data: dict[str, Any]
) -> None:
    model = _run_symbols(_symbol_table(engine), "", **data)
    assert model.polygons == []


@pytest.mark.parametrize(
    ("layer", "reading", "text"),
    [
        ("a", chr(0x2264), chr(0x2264)),
        ("a, deg", chr(0x2264), "a, deg"),
        # A bar reads as a rule of the grid and leaves no text.
        ("a", "|", "a"),
        ("a", chr(0x2502), "a"),
        ("a", "**" + chr(0x2502) + "**", "a"),
        ("a", "+\n" + chr(0x2212), "a"),
    ],
    ids=["one-glyph", "more-text", "bar", "box-bar", "bold-bar", "two-symbols"],
)
def test_symbol_alone_in_the_cell_of_a_misread_font(
    engine: Loader, layer: str, reading: str, text: str
) -> None:
    table = _symbol_table(engine)
    line = table.cells[1].text_lines[0]
    line["text"] = layer
    line["chars"] = [{"char": char, "font": _SYMBOL} for char in layer]

    _run_symbols(table, reading)

    assert table.texts()[1] == [text]
