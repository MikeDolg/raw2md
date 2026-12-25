"""The re-read of blocks and marked lines on the pages that keep their layer."""

from __future__ import annotations

import types
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image, ImageDraw

from ._helpers import Loader, engine_copy


@pytest.fixture
def ocr(engine_loader: Loader) -> types.ModuleType:
    return engine_loader("marker.builders.ocr")


@pytest.fixture
def engine_loader() -> Iterator[Loader]:
    with engine_copy() as load:
        yield load


def test_caret_marks_a_line(ocr: types.ModuleType) -> None:
    assert ocr.has_layer_mark("## ^ ^Jnstal1ati0n Gu1de^")


def test_replacement_char_marks_a_line(ocr: types.ModuleType) -> None:
    assert ocr.has_layer_mark(f"Setup {chr(0xFFFD)} guide")


def test_clean_line_is_not_marked(ocr: types.ModuleType) -> None:
    assert not ocr.has_layer_mark("Installation Guide 3.4-5")


_COMMON = {"a", "i"}


@pytest.mark.parametrize(
    "text",
    [
        "the speed a = 4",
        "about 3 \u2264 the load",
        "the value ^ of the load",
        "the value v_1 of the load",
        "the value \\ of the load",
        "heat to 90 \u00b0 first",
        "the value \ufffd of the load",
        "the p\u0440essure of the load",
        "the angle aB of the load",
        "the force F2 of the load",
        "the load cos4 of the beam",
        "the load p!q of the beam",
        "the force F of the load",
        "the force (F), then",
    ],
    ids=[
        "equals",
        "math-sign",
        "caret",
        "underscore",
        "backslash",
        "degree",
        "replacement-char",
        "mixed-scripts",
        "case-jump",
        "one-letter-index",
        "three-letter-index",
        "sign-in-word",
        "rare-letter",
        "rare-letter-in-brackets",
    ],
)
def test_formula_sign_marks_a_line(ocr: types.ModuleType, text: str) -> None:
    assert ocr.has_formula_sign(text, _COMMON)


@pytest.mark.parametrize(
    "text",
    [
        "A plain line of an invented book.",
        "I saw a well-made door, and/or a gate (open).",
        "the reader\u2019s copy \u2013 page 12, 1990\u20131994",
        "the bridge of 1912 (see p.15) at 12:30",
        "NASA and UNESCO met in room 14b",
        "a soft\u00adhyphen in the line",
        "\u4f7f\u7528CPU\u8fdb\u884c\uff0c\u7b2c3\u7ae0\u3002",
        "\u6f22\u5b57\u3068\u30ab\u30bf\u30ab\u30ca",
        "N\u00ba 7 of the series",
    ],
    ids=[
        "prose",
        "prose-signs",
        "dashes-and-quotes",
        "numbers",
        "capitals",
        "soft-hyphen",
        "han-with-latin",
        "han-with-kana",
        "ordinal-sign",
    ],
)
def test_prose_has_no_formula_sign(ocr: types.ModuleType, text: str) -> None:
    assert not ocr.has_formula_sign(text, _COMMON)


def test_common_letters_stand_alone_in_enough_lines(ocr: types.ModuleType) -> None:
    lines = ["a plain line"] * 97 + ["A door and a gate", "the axis x", "the axis X"]
    assert ocr.common_letters(lines) == {"a", "x"}
    assert ocr.common_letters([*lines, "one more line"]) == {"a"}


def test_common_letters_of_no_lines(ocr: types.ModuleType) -> None:
    assert ocr.common_letters([]) == set()


def test_center_inside_a_block(ocr: types.ModuleType) -> None:
    blocks = [[0.0, 0.0, 100.0, 100.0]]
    assert ocr.bbox_center_in_blocks([40.0, 40.0, 60.0, 50.0], blocks)


def test_center_outside_with_edge_overlap(ocr: types.ModuleType) -> None:
    blocks = [[0.0, 0.0, 100.0, 100.0]]
    assert not ocr.bbox_center_in_blocks([90.0, 40.0, 130.0, 50.0], blocks)


def test_center_without_blocks(ocr: types.ModuleType) -> None:
    assert not ocr.bbox_center_in_blocks([0.0, 0.0, 10.0, 10.0], [])


def test_excluded_blocks_name_the_issue_types(ocr: types.ModuleType) -> None:
    names = {block.name for block in ocr.REREAD_EXCLUDED_BLOCKS}
    assert names == {"Picture", "Figure", "Table", "Form", "TableOfContents"}


@pytest.mark.parametrize(
    ("length", "limit"),
    [
        (0, 64),
        (5, 64),
        (6, 128),
        (26, 128),
        (27, 256),
        (69, 256),
        (70, 512),
        (154, 512),
        (155, 512),
        (2000, 512),
    ],
)
def test_token_limit_steps(ocr: types.ModuleType, length: int, limit: int) -> None:
    assert ocr.reread_token_limit("x" * length) == limit


def test_accepts_clean_text(ocr: types.ModuleType) -> None:
    assert ocr.accept_reread("Installation Guide")


@pytest.mark.parametrize("text", ["", "   "])
def test_rejects_empty_text(ocr: types.ModuleType, text: str) -> None:
    assert not ocr.accept_reread(text)


@pytest.mark.parametrize("text", ["Guide ^ here", f"Guide {chr(0xFFFD)} here"])
def test_rejects_mark_outside_math(ocr: types.ModuleType, text: str) -> None:
    assert not ocr.accept_reread(text)


def test_accepts_caret_inside_math(ocr: types.ModuleType) -> None:
    text = 'Power <math display="inline">x^2 + y^3</math> of two'
    assert ocr.accept_reread(text)


def test_rejects_caret_after_math(ocr: types.ModuleType) -> None:
    text = "Power <math>x^2</math> then ^"
    assert not ocr.accept_reread(text)


def test_rejects_repeat_of_five(ocr: types.ModuleType) -> None:
    assert not ocr.accept_reread("Total " + "abc" * 5)


def test_accepts_repeat_of_four(ocr: types.ModuleType) -> None:
    assert ocr.accept_reread("Total " + "abc" * 4)


def test_accepts_short_group_repeated(ocr: types.ModuleType) -> None:
    assert ocr.accept_reread("Rule " + "ab" * 8)


def test_rejects_empty_group_inside_math(ocr: types.ModuleType) -> None:
    assert not ocr.accept_reread("Value <math>x_{}</math>")


def test_accepts_empty_group_outside_math(ocr: types.ModuleType) -> None:
    assert ocr.accept_reread("Set {} is empty")


_PAGE = (600.0, 800.0)
_MARKED = "## ^ ^Jnstal1ati0n Gu1de^"
_LONG_MARKED = "Step two: ^onnect the cab1e to the p0rt and t^rn the key"


class _Model:
    """Returns the raw reading set for the top edge of each polygon, in order.

    `calls` holds the calls for lines, which carry a token limit, and
    `block_calls` the calls for blocks. A block without a reading reads empty.
    """

    def __init__(
        self,
        recognition: types.ModuleType,
        readings: dict[int, str],
        blocks: dict[int, str],
        cut: bool,
    ) -> None:
        self.recognition = recognition
        self.readings = readings
        self.blocks = blocks
        self.cut = cut
        self.calls: list[dict[str, Any]] = []
        self.block_calls: list[dict[str, Any]] = []

    def __call__(self, **kwargs: Any) -> list[Any]:
        is_line = "max_tokens" in kwargs
        (self.calls if is_line else self.block_calls).append(kwargs)
        return [
            self.recognition.OCRResult(
                text_lines=[self._line(polygon, is_line) for polygon in page_polygons],
                image_bbox=[0, 0, *_PAGE],
            )
            for page_polygons in kwargs["polygons"]
        ]

    def _line(self, polygon: list[list[int]], is_line: bool) -> Any:
        top = polygon[0][1]
        text = self.readings[top] if is_line else self.blocks.get(top, "")
        corners = [[float(x), float(y)] for x, y in polygon]
        return self.recognition.TextLine(
            text=text, polygon=corners, chars=[], cut=self.cut
        )


class _Builder:
    """Builds pages of layer lines and runs the OCR builder on them."""

    def __init__(self, engine: Loader) -> None:
        self.engine = engine
        self.schema = engine("marker.schema")
        self.pages: list[Any] = []

    def box(self, box: tuple[float, float, float, float]) -> Any:
        return self.engine("marker.schema.polygon").PolygonBox.from_bbox(list(box))

    def page(self, method: str = "pdftext") -> Any:
        page = self.engine("marker.schema.groups.page").PageGroup(
            polygon=self.box((0.0, 0.0, *_PAGE)),
            page_id=len(self.pages),
            text_extraction_method=method,
            lowres_image=Image.new("RGB", (int(_PAGE[0]), int(_PAGE[1])), "white"),
            highres_image=Image.new("RGB", (int(_PAGE[0]), int(_PAGE[1]))),
        )
        self.pages.append(page)
        return page

    def block(
        self, page: Any, name: str, box: tuple[float, float, float, float]
    ) -> Any:
        block_type = getattr(self.schema.BlockTypes, name)
        block_class = self.engine("marker.schema.registry").get_block_class(block_type)
        block = page.add_full_block(
            block_class(polygon=self.box(box), page_id=page.page_id)
        )
        page.add_structure(block)
        return block

    def print_words(self, page: Any, tops: range) -> None:
        """Ink across the page at each height; a layer line at it covers it."""
        draw = ImageDraw.Draw(page.lowres_image)
        for top in tops:
            for x in range(48, 552, 8):
                draw.rectangle((x, top + 3, x + 3, top + 14), fill="black")

    def line(
        self,
        page: Any,
        block: Any,
        top: int,
        text: str,
        url: str | None = None,
        font: str = "Invented",
    ) -> Any:
        box = (40.0, float(top), 560.0, float(top + 18))
        line = page.add_full_block(
            self.engine("marker.schema.text.line").Line(
                polygon=self.box(box),
                page_id=page.page_id,
                text_extraction_method="pdftext",
            )
        )
        block.add_structure(line)
        span = page.add_full_block(
            self.engine("marker.schema.text.span").Span(
                polygon=self.box(box),
                page_id=page.page_id,
                text=text,
                font=font,
                font_weight=400,
                font_size=12,
                minimum_position=0,
                maximum_position=len(text),
                formats=["plain"],
                url=url,
                text_extraction_method="pdftext",
            )
        )
        line.add_structure(span)
        return line

    def text_page(self, texts: dict[int, str], method: str = "pdftext") -> Any:
        page = self.page(method)
        block = self.block(page, "Text", (40.0, 100.0, 560.0, 700.0))
        for top, text in texts.items():
            self.line(page, block, top, text)
        return page

    def run(
        self,
        readings: dict[int, str],
        scan_pages: set[int],
        blocks: dict[int, str] | None = None,
        cut: bool = False,
    ) -> _Model:
        document = self.engine("marker.schema.document").Document(
            filepath="invented.pdf", pages=self.pages
        )
        model = _Model(self.engine("surya.recognition"), readings, blocks or {}, cut)
        provider = SimpleNamespace(
            scan_pages=scan_pages,
            page_lines={
                page.page_id: self._layer(document, page) for page in self.pages
            },
            get_page_bbox=lambda page_id: self.box((0.0, 0.0, *_PAGE)),
        )
        builder = self.engine("marker.builders.ocr").OcrBuilder(
            recognition_model=model, config={"recognition_batch_size": 1}
        )
        builder(document, provider)
        self.document = document
        return model

    def _layer(self, document: Any, page: Any) -> list[Any]:
        types = self.schema.BlockTypes
        return [
            SimpleNamespace(spans=line.contained_blocks(document, [types.Span]))
            for line in page.contained_blocks(document, [types.Line])
        ]

    def text(self, line: Any) -> str:
        text: str = line.raw_text(self.document)
        return text


def _first_line(page: Any, builder: _Builder) -> Any:
    lines: list[Any] = page.contained_blocks(
        builder.document, [builder.schema.BlockTypes.Line]
    )
    return lines[0]


def test_accepted_reading_replaces_the_line(engine: Loader) -> None:
    builder = _Builder(engine)
    page = builder.text_page({120: _MARKED})

    builder.run({120: "Installation Guide"}, {0})

    line = _first_line(page, builder)
    assert builder.text(line) == "Installation Guide\n"
    assert line.text_extraction_method == "surya"


def test_page_keeps_the_layer_method(engine: Loader) -> None:
    builder = _Builder(engine)
    page = builder.text_page({120: _MARKED})

    builder.run({120: "Installation Guide"}, {0})

    assert page.text_extraction_method == "pdftext"


def test_rejected_reading_keeps_the_layer(engine: Loader) -> None:
    builder = _Builder(engine)
    page = builder.text_page({120: _MARKED})

    model = builder.run({120: "Insta^lation Guide"}, {0})

    line = _first_line(page, builder)
    assert len(model.calls) == 1
    assert builder.text(line) == _MARKED
    assert line.text_extraction_method == "pdftext"


def test_cut_reading_keeps_the_layer(engine: Loader) -> None:
    builder = _Builder(engine)
    page = builder.text_page({120: _MARKED})

    builder.run({120: "Installation"}, {0}, cut=True)

    line = _first_line(page, builder)
    assert builder.text(line) == _MARKED
    assert line.text_extraction_method == "pdftext"


def test_reading_of_tags_alone_keeps_the_layer(engine: Loader) -> None:
    builder = _Builder(engine)
    page = builder.text_page({120: _MARKED})

    builder.run({120: "<b></b>"}, {0})

    line = _first_line(page, builder)
    assert builder.text(line) == _MARKED
    assert line.text_extraction_method == "pdftext"


def test_reading_of_blanks_in_tags_keeps_the_layer(engine: Loader) -> None:
    builder = _Builder(engine)
    page = builder.text_page({120: _MARKED})

    builder.run({120: "<b> </b>"}, {0})

    line = _first_line(page, builder)
    assert builder.text(line) == _MARKED
    assert line.text_extraction_method == "pdftext"


def test_line_with_character_blocks_is_read(engine: Loader) -> None:
    builder = _Builder(engine)
    page = builder.text_page({120: _MARKED})
    span = page.contained_blocks(
        builder.engine("marker.schema.document").Document(
            filepath="invented.pdf", pages=builder.pages
        ),
        [builder.schema.BlockTypes.Span],
    )[0]
    char = page.add_full_block(
        builder.engine("marker.schema.text.char").Char(
            polygon=span.polygon, page_id=page.page_id, text="#", idx=0
        )
    )
    span.add_structure(char)

    model = builder.run({120: "Installation Guide"}, {0})

    assert len(model.calls) == 1
    assert builder.text(_first_line(page, builder)) == "Installation Guide\n"


def test_only_marked_lines_go_to_the_model(engine: Loader) -> None:
    builder = _Builder(engine)
    builder.text_page({120: "A clean invented line", 160: _MARKED})

    model = builder.run({160: "Installation Guide"}, {0})

    line_polygon = [[40, 160], [560, 160], [560, 178], [40, 178]]
    assert [call["polygons"] for call in model.calls] == [[[line_polygon]]]


@pytest.mark.parametrize("picture", ["Picture", "Figure"])
def test_text_line_under_a_picture_frame_is_read(engine: Loader, picture: str) -> None:
    builder = _Builder(engine)
    builder.text_page({120: _MARKED})
    page = builder.pages[0]
    frame = builder.block(page, picture, (0.0, 50.0, 600.0, 300.0))
    builder.line(page, frame, 200, _MARKED)

    model = builder.run({120: "Installation Guide"}, {0})

    line_polygon = [[40, 120], [560, 120], [560, 138], [40, 138]]
    assert [call["polygons"] for call in model.calls] == [[[line_polygon]]]


def test_page_off_the_scan_set_goes_nowhere(engine: Loader) -> None:
    builder = _Builder(engine)
    page = builder.text_page({120: _MARKED})

    model = builder.run({}, set())

    assert model.calls == []
    assert builder.text(_first_line(page, builder)) == _MARKED


def test_page_read_by_the_model_goes_nowhere(engine: Loader) -> None:
    builder = _Builder(engine)
    page = builder.page("surya")
    builder.line(
        page, builder.block(page, "Equation", (40.0, 100.0, 560.0, 200.0)), 120, _MARKED
    )

    model = builder.run({}, {0})

    assert model.calls == []


@pytest.mark.parametrize("name", ["Picture", "Figure"])
def test_line_of_a_picture_goes_nowhere(engine: Loader, name: str) -> None:
    builder = _Builder(engine)
    page = builder.page()
    picture = builder.block(page, name, (40.0, 100.0, 560.0, 200.0))
    builder.line(page, picture, 120, _MARKED)

    model = builder.run({}, {0})

    assert model.calls == []


@pytest.mark.parametrize("name", ["Table", "Form", "TableOfContents"])
def test_line_in_an_excluded_block_goes_nowhere(engine: Loader, name: str) -> None:
    builder = _Builder(engine)
    page = builder.page()
    text = builder.block(page, "Text", (40.0, 100.0, 560.0, 700.0))
    builder.line(page, text, 120, _MARKED)
    builder.block(page, name, (0.0, 100.0, 600.0, 150.0))

    model = builder.run({}, {0})

    assert model.calls == []


def test_line_in_an_equation_is_read(engine: Loader) -> None:
    builder = _Builder(engine)
    page = builder.page()
    equation = builder.block(page, "Equation", (40.0, 100.0, 560.0, 200.0))
    builder.line(page, equation, 120, _MARKED)

    model = builder.run({120: "Installation Guide"}, {0})

    assert len(model.calls) == 1


def test_one_call_for_each_token_limit(engine: Loader) -> None:
    builder = _Builder(engine)
    builder.text_page({120: _LONG_MARKED, 160: _MARKED})
    builder.text_page({200: _MARKED})

    model = builder.run(
        {120: "Step two", 160: "Installation Guide", 200: "Setup Guide"},
        {0, 1},
    )

    assert [call["max_tokens"] for call in model.calls] == [128, 256]
    assert [len(call["images"]) for call in model.calls] == [2, 1]
    assert [len(polygons) for polygons in model.calls[0]["polygons"]] == [1, 1]


def test_readings_return_to_their_lines(engine: Loader) -> None:
    builder = _Builder(engine)
    first = builder.text_page({120: _LONG_MARKED, 160: _MARKED})
    second = builder.text_page({200: _MARKED})

    builder.run(
        {120: "Step two", 160: "Installation Guide", 200: "Setup Guide"},
        {0, 1},
    )

    line_type = builder.schema.BlockTypes.Line
    texts = [
        builder.text(line)
        for page in (first, second)
        for line in page.contained_blocks(builder.document, [line_type])
    ]
    assert texts == ["Step two\n", "Installation Guide\n", "Setup Guide\n"]


_FORMULA_LINES = {120: "The total area is given by S = VT,", 160: "in square units."}
_FORMULA_READ = "The total area is given by \\(S^{2} = VT\\), in square units."


def _block_text(builder: _Builder, page: Any) -> str:
    text: str = page.structure_blocks(builder.document)[0].raw_text(builder.document)
    return text


def _layer_text(lines: dict[int, str]) -> str:
    return "".join(line + "\n" for line in lines.values())


def test_formula_block_is_read_whole(engine: Loader) -> None:
    builder = _Builder(engine)
    page = builder.text_page(_FORMULA_LINES)

    model = builder.run({}, {0}, {100: _FORMULA_READ})

    polygon = [[40, 100], [560, 100], [560, 700], [40, 700]]
    assert [call["polygons"] for call in model.block_calls] == [[[polygon]]]
    assert model.block_calls[0]["recognition_batch_size"] == 1
    types = builder.schema.BlockTypes
    spans = page.contained_blocks(builder.document, [types.Span])
    assert [(span.text, "math" in span.formats) for span in spans] == [
        ("The total area is given by ", False),
        ("S^{2}=VT", True),
        (", in square units.\n", False),
    ]
    block = page.structure_blocks(builder.document)[0]
    assert block.text_extraction_method == "surya"
    assert page.text_extraction_method == "pdftext"


def test_caret_of_an_accepted_formula_is_not_read_again(engine: Loader) -> None:
    builder = _Builder(engine)
    builder.text_page({120: "The area S^ = VT"})

    model = builder.run({}, {0}, {100: _FORMULA_READ})

    assert len(model.block_calls) == 1
    assert model.calls == []


def test_read_block_keeps_the_frames_of_its_layer_lines(engine: Loader) -> None:
    builder = _Builder(engine)
    page = builder.text_page(_FORMULA_LINES)

    builder.run({}, {0}, {100: _FORMULA_READ})

    block = page.structure_blocks(builder.document)[0]
    frames = [frame.bbox for frame in block.line_polygons(builder.document)]
    assert frames == [[40, 120, 560, 138], [40, 160, 560, 178]]


def test_read_block_keeps_a_link_once(engine: Loader) -> None:
    builder = _Builder(engine)
    page = builder.page()
    block = builder.block(page, "Text", (40.0, 100.0, 560.0, 700.0))
    builder.line(page, block, 120, "area", url="https://example.org/area")
    builder.line(page, block, 160, "S = VT")

    builder.run({}, {0}, {100: "The area\n\n\\(S = VT\\) is an area"})

    spans = page.contained_blocks(builder.document, [builder.schema.BlockTypes.Span])
    assert [span.text for span in spans if span.url] == ["area"]


def test_line_formula_with_a_link_is_not_repeated(engine: Loader) -> None:
    builder = _Builder(engine)
    page = builder.page()
    block = builder.block(page, "Text", (40.0, 100.0, 560.0, 700.0))
    # The label of the layer ends in a space and its reading does not.
    builder.line(page, block, 120, "x^2 ", url="https://example.org/note")

    builder.run({120: "\\(x^2\\)"}, {0}, {100: "no formula"})

    spans = page.contained_blocks(builder.document, [builder.schema.BlockTypes.Span])
    live = [span for span in spans if "math" in span.formats]
    assert [(span.text.strip(), bool(span.url)) for span in live] == [("x^2", True)]


def test_read_block_keeps_a_link_out_of_a_formula(engine: Loader) -> None:
    builder = _Builder(engine)
    page = builder.page()
    block = builder.block(page, "Text", (40.0, 100.0, 560.0, 700.0))
    builder.line(page, block, 120, "2", url="https://example.org/note")
    builder.line(page, block, 160, "S = VT")

    builder.run({}, {0}, {100: "\\(x^{2}\\) is the note 2"})

    spans = page.contained_blocks(builder.document, [builder.schema.BlockTypes.Span])
    linked = [span for span in spans if span.url]
    assert [span.text for span in linked] == ["2"]
    assert "math" not in linked[0].formats


@pytest.mark.parametrize(
    "reading",
    [
        "",
        "The total area is given by S = VT, in square units.",
        "The price is $15 00 for the set",
        "The price is \\( \\) for the set",
        "The area \\(\\frac{S}{}\\) in square units",
        "The area ^ is \\(S = VT\\)",
        "The area \\(S = VT\\) " + "in units " * 5,
    ],
    ids=[
        "empty",
        "no-formula",
        "price",
        "blank-formula",
        "empty-fraction",
        "mark-outside-math",
        "repeat",
    ],
)
def test_refused_block_reading_keeps_the_layer(engine: Loader, reading: str) -> None:
    builder = _Builder(engine)
    page = builder.text_page(_FORMULA_LINES)

    model = builder.run({}, {0}, {100: reading})

    assert len(model.block_calls) == 1
    assert _block_text(builder, page) == _layer_text(_FORMULA_LINES)
    block = page.structure_blocks(builder.document)[0]
    assert block.text_extraction_method != "surya"


def test_reading_cut_at_the_token_limit_keeps_the_layer(engine: Loader) -> None:
    builder = _Builder(engine)
    page = builder.text_page(_FORMULA_LINES)

    builder.run({}, {0}, {100: _FORMULA_READ}, cut=True)

    assert _block_text(builder, page) == _layer_text(_FORMULA_LINES)


def test_marked_line_of_a_refused_block_is_read_alone(engine: Loader) -> None:
    builder = _Builder(engine)
    page = builder.text_page({120: "The area S = VT", 160: _MARKED})

    model = builder.run({160: "Installation Guide"}, {0}, {100: "The area S = VT"})

    assert len(model.block_calls) == 1
    assert len(model.calls) == 1
    assert _block_text(builder, page) == "The area S = VT\nInstallation Guide\n"


def test_block_of_plain_lines_goes_nowhere(engine: Loader) -> None:
    builder = _Builder(engine)
    builder.text_page({120: "A clean invented line"})

    model = builder.run({}, {0})

    assert model.block_calls == []


@pytest.mark.parametrize("name", ["PageHeader", "PageFooter", "Equation", "Table"])
def test_formula_in_a_skipped_block_goes_nowhere(engine: Loader, name: str) -> None:
    builder = _Builder(engine)
    page = builder.page()
    block = builder.block(page, name, (40.0, 100.0, 560.0, 200.0))
    builder.line(page, block, 120, "S = VT")

    model = builder.run({}, {0})

    assert model.block_calls == []


def test_overlapping_blocks_are_not_read_whole(engine: Loader) -> None:
    builder = _Builder(engine)
    page = builder.text_page({120: "The area S = VT", 160: _MARKED})
    builder.block(page, "Text", (40.0, 300.0, 560.0, 600.0))

    model = builder.run({160: "Installation Guide"}, {0}, {100: _FORMULA_READ})

    assert model.block_calls == []
    assert len(model.calls) == 1


def test_overlap_of_other_blocks_leaves_a_formula_block(engine: Loader) -> None:
    builder = _Builder(engine)
    page = builder.text_page(_FORMULA_LINES)
    builder.block(page, "PageHeader", (40.0, 30.0, 560.0, 50.0))
    builder.block(page, "PageFooter", (540.0, 32.0, 558.0, 48.0))

    model = builder.run({}, {0}, {100: _FORMULA_READ})

    assert len(model.block_calls) == 1


def test_formula_block_off_the_scan_set_goes_nowhere(engine: Loader) -> None:
    builder = _Builder(engine)
    page = builder.text_page(_FORMULA_LINES)

    model = builder.run({}, set(), {100: _FORMULA_READ})

    assert model.block_calls == []
    assert _block_text(builder, page) == _layer_text(_FORMULA_LINES)


def test_block_readings_return_to_their_blocks(engine: Loader) -> None:
    builder = _Builder(engine)
    first = builder.text_page({120: "The area S = VT"})
    builder.text_page({120: "A clean invented line"})
    third = builder.page()
    for top in (100, 300):
        box = (40.0, float(top), 560.0, float(top + 100))
        builder.line(third, builder.block(third, "Text", box), top + 20, "S = VT")

    model = builder.run(
        {}, {0, 1, 2}, {100: "One \\(S = VT\\)", 300: "Two \\(S = VT\\)"}
    )

    assert [len(polygons) for polygons in model.block_calls[0]["polygons"]] == [1, 2]
    assert _block_text(builder, first) == "One S=VT\n"
    texts = [
        block.raw_text(builder.document)
        for block in third.structure_blocks(builder.document)
    ]
    assert texts == ["One S=VT\n", "Two S=VT\n"]


def test_only_a_scan_page_on_its_layer_gets_the_common_letters(engine: Loader) -> None:
    builder = _Builder(engine)
    scan = builder.text_page({120: "a clean invented line"})
    digital = builder.text_page({120: "a clean invented line"})
    read = builder.text_page({120: "a clean invented line"}, method="surya")

    builder.run({}, {0, 2})

    assert scan.common_letters == {"a"}
    assert digital.common_letters is None
    assert read.common_letters is None
    # The debug dump of the pages goes to JSON, which holds no set.
    assert "common_letters" not in scan.model_dump()


_LEFT_OUT = "A label that the layer leaves out"


def _live_text(builder: _Builder, page: Any) -> list[str]:
    return [
        block.raw_text(builder.document)
        for block in page.structure_blocks(builder.document)
    ]


@pytest.mark.parametrize("scan_pages", [set(), {0}], ids=["digital", "scan"])
def test_block_off_the_layer_is_read(engine: Loader, scan_pages: set[int]) -> None:
    builder = _Builder(engine)
    page = builder.page()
    kept = builder.block(page, "Text", (40.0, 100.0, 560.0, 180.0))
    builder.line(page, kept, 120, "A clean invented line")
    empty = builder.block(page, "Caption", (40.0, 300.0, 560.0, 340.0))
    builder.print_words(page, range(120, 121))
    builder.print_words(page, range(310, 311))

    model = builder.run({}, scan_pages, {300: _LEFT_OUT})

    polygon = [[40, 300], [560, 300], [560, 340], [40, 340]]
    assert [call["polygons"] for call in model.block_calls] == [[[polygon]]]
    assert _live_text(builder, page) == ["A clean invented line\n", _LEFT_OUT + "\n"]
    assert empty.text_extraction_method == "surya"
    assert page.text_extraction_method == "pdftext"


def test_block_under_its_layer_goes_nowhere(engine: Loader) -> None:
    builder = _Builder(engine)
    page = builder.text_page({120: "A clean invented line", 160: "and one more"})
    builder.print_words(page, range(120, 161, 40))

    model = builder.run({}, set())

    assert model.block_calls == []


def test_block_half_off_the_layer_is_read_whole(engine: Loader) -> None:
    builder = _Builder(engine)
    page = builder.text_page({120: "A clean invented line"})
    builder.print_words(page, range(120, 201, 40))

    builder.run({}, set(), {100: "A clean invented line\n\nand two\n\nmore"})

    assert _block_text(builder, page) == "A clean invented line\nand two\nmore\n"


@pytest.mark.parametrize(
    "reading",
    ["", "---", "**\u2022**", "Total " + "abc" * 5],
    ids=["empty", "rule", "marker", "repeat"],
)
def test_refused_reading_of_a_left_out_block(engine: Loader, reading: str) -> None:
    builder = _Builder(engine)
    page = builder.text_page({120: "A clean invented line"})
    builder.print_words(page, range(120, 201, 40))

    model = builder.run({}, set(), {100: reading})

    assert len(model.block_calls) == 1
    assert _block_text(builder, page) == "A clean invented line\n"


def test_cut_reading_of_a_left_out_block_is_refused(engine: Loader) -> None:
    builder = _Builder(engine)
    page = builder.text_page({120: "A clean invented line"})
    builder.print_words(page, range(120, 201, 40))

    builder.run({}, set(), {100: _LEFT_OUT}, cut=True)

    assert _block_text(builder, page) == "A clean invented line\n"


@pytest.mark.parametrize(
    "name", ["PageHeader", "PageFooter", "Equation", "Picture", "Table"]
)
def test_skipped_block_off_the_layer_goes_nowhere(engine: Loader, name: str) -> None:
    builder = _Builder(engine)
    page = builder.page()
    builder.block(page, name, (40.0, 100.0, 560.0, 200.0))
    builder.print_words(page, range(120, 121))

    model = builder.run({}, set())

    assert model.block_calls == []


def test_page_read_by_the_model_has_no_left_out_blocks(engine: Loader) -> None:
    builder = _Builder(engine)
    page = builder.page("surya")
    builder.block(page, "Text", (40.0, 100.0, 560.0, 200.0))
    builder.print_words(page, range(120, 121))

    model = builder.run({}, {0})

    # The one call is the OCR of the page.
    assert len(model.block_calls) == 1


def test_two_frames_around_one_text_give_one_reading(engine: Loader) -> None:
    builder = _Builder(engine)
    page = builder.page()
    builder.block(page, "Text", (60.0, 304.0, 540.0, 336.0))
    builder.block(page, "SectionHeader", (40.0, 300.0, 560.0, 340.0))
    builder.print_words(page, range(310, 311))

    builder.run({}, set(), {300: f"1. {_LEFT_OUT}", 304: f"{_LEFT_OUT.upper()}."})

    assert _live_text(builder, page) == ["", f"1. {_LEFT_OUT}\n"]


def test_overlapping_frames_keep_different_lines(engine: Loader) -> None:
    builder = _Builder(engine)
    page = builder.page()
    builder.block(page, "Text", (40.0, 320.0, 300.0, 340.0))
    builder.block(page, "Text", (40.0, 300.0, 560.0, 334.0))
    builder.print_words(page, range(302, 323, 20))

    builder.run({}, set(), {300: _LEFT_OUT, 320: "and its second line"})

    assert _live_text(builder, page) == ["and its second line\n", _LEFT_OUT + "\n"]


def test_same_text_in_two_places_stays_twice(engine: Loader) -> None:
    builder = _Builder(engine)
    page = builder.page()
    for top in (300, 400):
        builder.block(page, "Caption", (40.0, float(top), 560.0, float(top + 40)))
        builder.print_words(page, range(top + 10, top + 11))

    builder.run({}, set(), {300: _LEFT_OUT, 400: _LEFT_OUT})

    assert _live_text(builder, page) == [_LEFT_OUT + "\n"] * 2


def test_left_out_block_inside_a_layer_block_is_read(engine: Loader) -> None:
    builder = _Builder(engine)
    page = builder.text_page(dict.fromkeys(range(120, 281, 40), "A clean line"))
    builder.block(page, "Text", (40.0, 400.0, 560.0, 440.0))
    builder.print_words(page, range(120, 281, 40))
    builder.print_words(page, range(410, 411))

    model = builder.run({}, set(), {400: _LEFT_OUT})

    assert [len(polygons) for polygons in model.block_calls[0]["polygons"]] == [1]
    assert _live_text(builder, page) == ["A clean line\n" * 5, _LEFT_OUT + "\n"]


def test_left_out_block_with_a_formula_sign_is_read_once(engine: Loader) -> None:
    builder = _Builder(engine)
    page = builder.text_page({120: "The area S = VT"})
    builder.print_words(page, range(120, 201, 40))

    model = builder.run({}, {0}, {100: _LEFT_OUT})

    assert [len(polygons) for polygons in model.block_calls[0]["polygons"]] == [1]
    assert _block_text(builder, page) == _LEFT_OUT + "\n"


_SYMBOL = "Invented-Symbol"
_ALPHA = chr(0x03B1)


def _page_with_symbols(builder: _Builder, name: str = "Text") -> Any:
    """A page whose second line holds a letter of a font with a wrong map."""
    page = builder.page()
    block = builder.block(page, name, (40.0, 100.0, 560.0, 700.0))
    builder.line(page, block, 120, "A clean invented line")
    builder.line(page, block, 160, "a", font=_SYMBOL)
    page.misread_fonts = {_SYMBOL}
    return page


def test_line_of_a_misread_font_is_read_alone(engine: Loader) -> None:
    builder = _Builder(engine)
    page = _page_with_symbols(builder)

    model = builder.run({160: _ALPHA}, set())

    line_polygon = [[40, 160], [560, 160], [560, 178], [40, 178]]
    assert [call["polygons"] for call in model.calls] == [[[line_polygon]]]
    assert _block_text(builder, page) == f"A clean invented line\n{_ALPHA}\n"
    assert page.text_extraction_method == "pdftext"


def test_page_without_a_misread_font_is_not_read(engine: Loader) -> None:
    builder = _Builder(engine)
    page = _page_with_symbols(builder)
    page.misread_fonts = set()

    assert builder.run({}, set()).calls == []


@pytest.mark.parametrize(
    "name", ["PageHeader", "PageFooter", "Equation", "Table", "Picture"]
)
def test_misread_font_in_a_block_of_no_layer_text(engine: Loader, name: str) -> None:
    builder = _Builder(engine)
    _page_with_symbols(builder, name)

    assert builder.run({}, set()).calls == []


@pytest.mark.parametrize("reading", ["", "...", "^ again"])
def test_refused_reading_keeps_the_line_of_a_misread_font(
    engine: Loader, reading: str
) -> None:
    builder = _Builder(engine)
    page = _page_with_symbols(builder)

    builder.run({160: reading}, set())

    assert _block_text(builder, page) == "A clean invented line\na\n"


def test_cut_reading_keeps_the_line_of_a_misread_font(engine: Loader) -> None:
    builder = _Builder(engine)
    page = _page_with_symbols(builder)

    builder.run({160: _ALPHA}, set(), cut=True)

    assert _block_text(builder, page) == "A clean invented line\na\n"


@pytest.mark.parametrize(
    ("reading", "other", "repeat"),
    [
        ("12.5", "125", False),
        ("12", "3120", False),
        ("-5", "5", False),
        ("in Internet", "Look in internet.", True),
        ("<b>Total</b>", "The total<br>sum", True),
        ("25 kg", "Scale:25 kg", True),
        ("Stop", "The label says \u201cStop\u201d.", True),
    ],
)
def test_repeat_of_a_neighbor_needs_the_same_words(
    engine: Loader, reading: str, other: str, repeat: bool
) -> None:
    builder = _Builder(engine)
    page = builder.page()
    small = builder.block(page, "Text", (40.0, 100.0, 300.0, 120.0))
    large = builder.block(page, "Text", (40.0, 100.0, 560.0, 140.0))
    recognition = engine("surya.recognition")

    def read(text: str) -> Any:
        polygon = [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]]
        return (
            engine("surya.recognition.xiaomi")
            .to_tag_stream(
                [
                    recognition.OCRResult(
                        text_lines=[
                            recognition.TextLine(text=text, polygon=polygon, chars=[])
                        ],
                        image_bbox=[0, 0, 1, 1],
                    )
                ],
                "Text Recognition:",
            )[0]
            .text_lines[0]
        )

    ocr_builder = engine("marker.builders.ocr").OcrBuilder(recognition_model=None)

    kept = [(large, read(other))]
    assert ocr_builder.repeats_neighbor(small, read(reading), kept) is repeat


@pytest.mark.parametrize("reading", ["\u2264", "\u00d7"], ids=["math", "times"])
def test_sign_alone_replaces_the_line_of_a_misread_font(
    engine: Loader, reading: str
) -> None:
    builder = _Builder(engine)
    page = _page_with_symbols(builder)

    builder.run({160: reading}, set())

    assert _block_text(builder, page) == f"A clean invented line\n{reading}\n"


def test_symbol_alone_keeps_a_longer_line_of_a_misread_font(engine: Loader) -> None:
    builder = _Builder(engine)
    page = builder.page()
    block = builder.block(page, "Text", (40.0, 100.0, 560.0, 700.0))
    builder.line(page, block, 160, "a, deg", font=_SYMBOL)
    page.misread_fonts = {_SYMBOL}

    builder.run({160: chr(0x2264)}, set())

    assert _block_text(builder, page) == "a, deg\n"
