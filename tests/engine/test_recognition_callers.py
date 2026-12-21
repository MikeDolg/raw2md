"""The three callers of the recognition model: what they send and what they get.

The OCR builder sends the whole block, and the lines only on a page whose
blocks overlap. The equation processor sends boxes, which take the formula
prompt; the OCR builder and the table processor send polygons, which take the
text prompt. Each caller turns the raw read of the model into the tag stream
and hands its batch size to the model: `recognition_batch_size`, or
`cell_batch_size` for the table processor.
"""

from __future__ import annotations

from types import ModuleType, SimpleNamespace
from typing import Any

from PIL import Image, ImageDraw

from ._helpers import Loader

_PAGE = (600.0, 800.0)


class _Model:
    """Records each call and returns one raw read per box or polygon."""

    def __init__(self, engine: Loader, read: str) -> None:
        self.schema = engine("surya.recognition.schema")
        self.read = read
        self.calls: list[dict[str, Any]] = []
        self.disable_tqdm = False

    def __call__(self, **kwargs: Any) -> list[Any]:
        self.calls.append(kwargs)
        pages = kwargs.get("polygons") or kwargs["bboxes"]
        corners = [[0.0, 0.0], [10.0, 0.0], [10.0, 10.0], [0.0, 10.0]]
        return [
            self.schema.OCRResult(
                text_lines=[
                    self.schema.TextLine(text=self.read, polygon=corners, chars=[])
                    for _ in page
                ],
                image_bbox=[0, 0, *_PAGE],
            )
            for page in pages
        ]


def _box(engine: Loader, box: tuple[float, float, float, float]) -> Any:
    return engine("marker.schema.polygon").PolygonBox.from_bbox(list(box))


def _page(engine: Loader, blocks: list[tuple[str, tuple[float, ...], int]]) -> Any:
    """A page of blocks, each with its type, its box, and its count of lines."""
    schema: ModuleType = engine("marker.schema")
    registry = engine("marker.schema.registry")
    page = engine("marker.schema.groups.page").PageGroup(
        polygon=_box(engine, (0.0, 0.0, *_PAGE)),
        page_id=0,
        text_extraction_method="surya",
        highres_image=Image.new("RGB", (int(_PAGE[0]), int(_PAGE[1])), "white"),
    )
    line_class = engine("marker.schema.text.line").Line
    for name, (x0, y0, x1, y1), count in blocks:
        block_class = registry.get_block_class(getattr(schema.BlockTypes, name))
        block = page.add_full_block(
            block_class(polygon=_box(engine, (x0, y0, x1, y1)), page_id=0)
        )
        page.add_structure(block)
        step = (y1 - y0) / count
        for index in range(count):
            top = y0 + index * step
            line = page.add_full_block(
                line_class(polygon=_box(engine, (x0, top, x1, top + step)), page_id=0)
            )
            block.add_structure(line)
    return page


def _read_page(engine: Loader, page: Any, model: _Model, config: dict[str, Any]) -> Any:
    document = engine("marker.schema.document").Document(
        filepath="invented.pdf", pages=[page]
    )
    provider = SimpleNamespace(
        scan_pages=set(),
        get_page_bbox=lambda page_id: _box(engine, (0.0, 0.0, *_PAGE)),
    )
    builder = engine("marker.builders.ocr").OcrBuilder(
        recognition_model=model, config=config
    )
    builder(document, provider)
    return document


def test_tall_block_of_many_lines_is_read_whole(engine: Loader) -> None:
    page = _page(engine, [("PageHeader", (50.0, 50.0, 550.0, 750.0), 30)])
    model = _Model(engine, "An invented header")

    _read_page(engine, page, model, {})

    assert [len(polygons) for polygons in model.calls[0]["polygons"]] == [1]
    assert model.calls[0]["polygons"][0][0] == [
        [50, 50],
        [550, 50],
        [550, 750],
        [50, 750],
    ]


def test_page_of_overlapping_blocks_is_read_by_lines(engine: Loader) -> None:
    page = _page(
        engine,
        [
            ("Text", (50.0, 100.0, 550.0, 200.0), 4),
            ("Text", (50.0, 120.0, 550.0, 220.0), 4),
        ],
    )
    model = _Model(engine, "An invented line")

    _read_page(engine, page, model, {})

    assert [len(polygons) for polygons in model.calls[0]["polygons"]] == [8]


def test_ocr_builder_reads_text_and_turns_it_into_tags(engine: Loader) -> None:
    page = _page(engine, [("Text", (50.0, 100.0, 550.0, 200.0), 3)])
    model = _Model(engine, "A **bold** word and $x^{2}$")

    document = _read_page(engine, page, model, {"recognition_batch_size": 3})

    call = model.calls[0]
    assert "bboxes" not in call
    assert call["recognition_batch_size"] == 3
    spans = page.contained_blocks(document, [engine("marker.schema").BlockTypes.Span])
    assert [(span.text, sorted(span.formats)) for span in spans] == [
        ("A ", ["plain"]),
        ("bold", ["bold", "plain"]),
        (" word and ", ["plain"]),
        ("x^{2}\n", ["math", "plain"]),
    ]


def test_ocr_builder_leaves_the_batch_size_to_the_model(engine: Loader) -> None:
    page = _page(engine, [("Text", (50.0, 100.0, 550.0, 200.0), 3)])
    model = _Model(engine, "An invented line")

    _read_page(engine, page, model, {})

    assert model.calls[0]["recognition_batch_size"] is None


def test_equation_processor_reads_boxes_as_formulas(engine: Loader) -> None:
    model = _Model(engine, "E = m c^{2}")
    processor = engine("marker.processors.equation").EquationProcessor(
        model, {"recognition_batch_size": 2}
    )
    image = Image.new("RGB", (200, 100), "white")

    reads = processor.get_latex_batched([image], [[[10.0, 10.0, 190.0, 60.0]]])

    assert reads == [['<math display="block">E=mc^{2}</math>']]
    call = model.calls[0]
    assert "polygons" not in call
    assert call["bboxes"] == [[[10.0, 10.0, 190.0, 60.0]]]
    assert call["recognition_batch_size"] == 2


def test_table_processor_reads_cells_as_text(engine: Loader) -> None:
    model = _Model(engine, "12.5")
    processor = engine("marker.processors.table").TableProcessor(
        model, None, None, {"cell_batch_size": 5}
    )
    image = Image.new("RGB", (200, 100), "white")
    draw = ImageDraw.Draw(image)
    # Strokes of a value: a solid block would be a fill, which reads blank.
    for x in range(20, 80, 8):
        draw.line([(x, 20), (x, 40)], fill="black", width=2)
    cell = engine("surya.table_rec.schema").TableCell(
        polygon=[[10, 10], [100, 10], [100, 50], [10, 50]],
        row_id=0,
        col_id=0,
        colspan=1,
        rowspan=1,
        within_row_id=0,
        cell_id=0,
        is_header=False,
    )

    results = processor.get_ocr_results(table_images=[image], ocr_polys=[[cell]])

    assert [line.text for line in results[0].text_lines] == ["12.5"]
    call = model.calls[0]
    assert "bboxes" not in call
    assert call["polygons"] == [[[[10, 10], [100, 10], [100, 50], [10, 50]]]]
    assert call["recognition_batch_size"] == 5


def test_table_processor_reads_cells_one_at_a_time_by_default(
    engine: Loader,
) -> None:
    model = _Model(engine, "12.5")
    processor = engine("marker.processors.table").TableProcessor(
        model, None, None, {"recognition_batch_size": 8}
    )
    image = Image.new("RGB", (200, 100), "white")
    draw = ImageDraw.Draw(image)
    for x in range(20, 80, 8):
        draw.line([(x, 20), (x, 40)], fill="black", width=2)
    cell = engine("surya.table_rec.schema").TableCell(
        polygon=[[10, 10], [100, 10], [100, 50], [10, 50]],
        row_id=0,
        col_id=0,
        colspan=1,
        rowspan=1,
        within_row_id=0,
        cell_id=0,
        is_header=False,
    )

    processor.get_ocr_results(table_images=[image], ocr_polys=[[cell]])

    assert model.calls[0]["recognition_batch_size"] == 1
