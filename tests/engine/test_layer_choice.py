"""The choice of the line builder between the text layer of a page and OCR."""

from __future__ import annotations

from collections.abc import Sequence
from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image

from ._helpers import Loader

_PAGE = (600.0, 800.0)
# The page images stand at two pixels to a unit of the page.
_SCALE = 2
_PRINTED = "The invented pump lifts water to the upper tank"
_SOUND = "Invented-Roman"
_BROKEN = "Invented-Broken"


def _shift(text: str) -> str:
    """The layer of a font whose map moves each letter by three."""
    return "".join(chr(ord(char) + 3) if char.isalpha() else char for char in text)


class _Reader:
    """Reads every line as printed, and records each call."""

    def __init__(self) -> None:
        self.disable_tqdm = False
        self.cut = False
        self.calls: list[dict[str, Any]] = []

    def __call__(self, **kwargs: Any) -> list[Any]:
        self.calls.append({**kwargs, "disable_tqdm": self.disable_tqdm})
        return [
            SimpleNamespace(
                text_lines=[SimpleNamespace(text=_PRINTED, cut=self.cut) for _ in page]
            )
            for page in kwargs["polygons"]
        ]


class _Detector:
    """Finds `boxes` on each page, and counts the pages that it gets.

    `join_rows` holds the last request to join the parts of a row.
    """

    def __init__(self) -> None:
        self.disable_tqdm = False
        self.pages = 0
        self.boxes: list[Any] = []
        self.join_rows = False

    def __call__(self, images: list[Any], join_rows: bool = False) -> list[Any]:
        self.pages += len(images)
        self.join_rows = join_rows
        return [SimpleNamespace(bboxes=self.boxes) for _ in images]


class _Document:
    """Pages of one block each, with the text layer of the block."""

    def __init__(self, engine: Loader) -> None:
        self.engine = engine
        self.pages: list[Any] = []
        self.page_lines: dict[int, list[Any]] = {}
        self.scan_pages: set[int] = set()
        self.lost_symbols: dict[int, list[list[float]]] = {}
        self.reader = _Reader()
        self.detector = _Detector()

    def box(self, box: tuple[float, float, float, float]) -> Any:
        return self.engine("marker.schema.polygon").PolygonBox.from_bbox(list(box))

    def page(
        self,
        *lines: tuple[str, str] | list[tuple[str, str]],
        block: str = "Text",
        scan: bool = False,
        step: float = 30.0,
        boxes: Sequence[tuple[float, float, float, float]] | None = None,
    ) -> None:
        """Add a page; each line gives the layer text and the font of its spans.

        The lines stand `step` apart, or at `boxes`.
        """
        if boxes is None:
            boxes = [
                (40.0, 100.0 + step * index, 400.0, 118.0 + step * index)
                for index in range(len(lines))
            ]
        page_id = len(self.pages)
        types = self.engine("marker.schema").BlockTypes
        registry = self.engine("marker.schema.registry")
        text = self.engine("marker.schema.text")
        size = (int(_PAGE[0]), int(_PAGE[1]))
        page = self.engine("marker.schema.groups.page").PageGroup(
            polygon=self.box((0.0, 0.0, *_PAGE)),
            page_id=page_id,
            structure=[],
            children=[],
            lowres_image=Image.new("RGB", size, "white"),
            highres_image=Image.new(
                "RGB", (size[0] * _SCALE, size[1] * _SCALE), "white"
            ),
        )
        block_class = registry.get_block_class(getattr(types, block))
        page.add_structure(
            page.add_full_block(
                block_class(polygon=self.box((30.0, 90.0, 560.0, 700.0)), page_id=0)
            )
        )
        self.pages.append(page)
        self.page_lines[page_id] = [
            self.engine("marker.providers").ProviderOutput(
                line=text.Line(polygon=self.box(box), page_id=page_id),
                spans=[
                    text.Span(
                        polygon=self.box(box),
                        page_id=page_id,
                        text=layer,
                        font=font,
                        font_weight=400,
                        font_size=12,
                        minimum_position=0,
                        maximum_position=len(layer),
                        formats=["plain"],
                    )
                    for layer, font in (line if isinstance(line, list) else [line])
                ],
            )
            for line, box in zip(lines, boxes, strict=True)
        ]
        if scan:
            self.scan_pages.add(page_id)

    def methods(self, **config: Any) -> list[str]:
        """The source of the text of each page after the choice."""
        self.all_lines(**config)
        return [page.text_extraction_method for page in self.pages]

    def all_lines(self, **config: Any) -> Any:
        """The layer lines and the OCR lines of each page."""
        builder = self.engine("marker.builders.line").LineBuilder(
            detection_model=self.detector,
            recognition_model=self.reader,
            config=config,
        )
        provider = SimpleNamespace(
            page_lines=self.page_lines,
            scan_pages=self.scan_pages,
            lost_symbols=self.lost_symbols,
            get_page_bbox=lambda page_id: self.pages[page_id].polygon,
        )
        document = self.engine("marker.schema.document").Document(
            filepath="invented.pdf", pages=self.pages
        )
        return builder.get_all_lines(document, provider)


def test_sound_layer_stays(engine: Loader) -> None:
    document = _Document(engine)
    document.page((_PRINTED, _SOUND))
    document.page((_PRINTED, _SOUND))

    assert document.methods() == ["pdftext", "pdftext"]
    assert document.detector.pages == 0


def test_pages_of_a_broken_font_go_to_ocr(engine: Loader) -> None:
    document = _Document(engine)
    document.page((_PRINTED, _SOUND))
    document.page((_PRINTED, _SOUND), (_shift(_PRINTED), _BROKEN))
    document.page((_shift(_PRINTED), _BROKEN))

    assert document.methods() == ["pdftext", "surya", "surya"]
    assert document.detector.pages == 2


def test_every_detected_box_becomes_a_line_of_an_ocr_page(engine: Loader) -> None:
    document = _Document(engine)
    document.page((_PRINTED, _SOUND))
    document.page((_shift(_PRINTED), _BROKEN))
    box = engine("surya.common.polygon").PolygonBox
    frames = [[40.0, 100.0, 400.0, 118.0], [40.0, 130.0, 400.0, 148.0]]
    document.detector.boxes = [
        box(polygon=frame, confidence=confidence)
        for frame, confidence in zip(frames, (0.5, None), strict=True)
    ]

    _, ocr_lines = document.all_lines()

    assert ocr_lines[0] == []
    assert [line.line.polygon.bbox for line in ocr_lines[1]] == frames
    assert document.detector.join_rows


def test_boxes_of_an_ocr_page_become_lines_row_by_row(engine: Loader) -> None:
    document = _Document(engine)
    document.page((_shift(_PRINTED), _BROKEN))
    box = engine("surya.common.polygon").PolygonBox
    number, formula = [40.0, 106.0, 90.0, 122.0], [120.0, 98.0, 400.0, 128.0]
    document.detector.boxes = [box(polygon=frame) for frame in (formula, number)]

    _, ocr_lines = document.all_lines()

    assert [line.line.polygon.bbox for line in ocr_lines[0]] == [number, formula]


@pytest.mark.parametrize("block", ["Table", "Form", "TableOfContents"])
def test_page_with_a_broken_font_in_a_table_alone_goes_to_ocr(
    engine: Loader, block: str
) -> None:
    document = _Document(engine)
    document.page((_shift(_PRINTED), _BROKEN))
    document.page((_shift("Mass"), _BROKEN), block=block)
    document.page(("Mass", _SOUND), block=block)

    assert document.methods() == ["surya", "surya", "pdftext"]


def test_table_alone_is_not_judged(engine: Loader) -> None:
    document = _Document(engine)
    document.page((_shift(_PRINTED), _BROKEN), block="Table")

    assert document.methods() == ["pdftext"]
    assert document.reader.calls == []


def test_each_scan_page_is_judged_alone(engine: Loader) -> None:
    document = _Document(engine)
    document.page((_PRINTED, _SOUND), scan=True)
    document.page((_shift(_PRINTED), _SOUND), scan=True)
    document.page((_PRINTED, _SOUND), scan=True)

    assert document.methods() == ["pdftext", "surya", "pdftext"]
    assert document.detector.pages == 1


def test_broken_font_of_a_document_leaves_its_scan_pages(engine: Loader) -> None:
    document = _Document(engine)
    document.page((_shift(_PRINTED), _BROKEN))
    document.page((_PRINTED, _BROKEN), scan=True)

    assert document.methods() == ["surya", "pdftext"]


def test_scan_page_without_a_line_to_judge_goes_to_ocr(engine: Loader) -> None:
    document = _Document(engine)
    document.page(("7 .", _SOUND), scan=True)
    document.page((_PRINTED, _SOUND), block="Picture", scan=True)

    assert document.methods() == ["surya", "surya"]
    assert document.reader.calls == []


def test_covered_lines_alone_judge_a_scan_page(engine: Loader) -> None:
    document = _Document(engine)
    document.page(*[(_PRINTED, _SOUND)] * 2, step=2.0, scan=True)
    document.page(*[(_shift(_PRINTED), _SOUND)] * 2, step=2.0, scan=True)

    assert document.methods() == ["pdftext", "surya"]


def test_cut_reading_gives_no_score(engine: Loader) -> None:
    document = _Document(engine)
    document.page((_PRINTED, _SOUND), scan=True)
    document.reader.cut = True

    # A page without a score fails.
    assert document.methods() == ["surya"]


def test_token_budget_follows_the_longest_line(engine: Loader) -> None:
    document = _Document(engine)
    document.page((f"{_PRINTED} {_PRINTED} {_PRINTED}", _SOUND), scan=True)
    document.page(("Fig. 14", _SOUND), scan=True)

    document.methods()

    assert document.reader.calls[0]["max_tokens"] == 512


def test_scan_page_that_goes_to_ocr_anyway_is_not_read(engine: Loader) -> None:
    document = _Document(engine)
    document.page(*[(_PRINTED, _SOUND)] * 4, step=2.0, scan=True)
    document.page(scan=True)

    assert document.methods() == ["surya", "surya"]
    assert document.reader.calls == []


def test_scan_page_is_not_read_without_ocr(engine: Loader) -> None:
    document = _Document(engine)
    document.page((_shift(_PRINTED), _SOUND), scan=True)

    assert document.methods(disable_ocr=True) == ["pdftext"]
    assert document.reader.calls == []


def test_page_without_a_layer_goes_to_ocr(engine: Loader) -> None:
    document = _Document(engine)
    document.page()
    document.page((_PRINTED, _SOUND))

    assert document.methods() == ["surya", "pdftext"]


def test_page_of_lines_over_each_other_goes_to_ocr(engine: Loader) -> None:
    document = _Document(engine)
    document.page(*[(_PRINTED, _SOUND)] * 4, step=2.0)

    assert document.methods() == ["surya"]


@pytest.mark.parametrize(("step", "method"), [(14.0, "pdftext"), (12.0, "surya")])
def test_neighbor_lines_may_touch_by_the_edges_of_their_frames(
    engine: Loader, step: float, method: str
) -> None:
    document = _Document(engine)
    document.page(*[(_PRINTED, _SOUND)] * 3, step=step)

    assert document.methods() == [method]


_UPPER = (40.0, 100.0, 400.0, 118.0)
_LOWER = (40.0, 120.0, 400.0, 138.0)


@pytest.mark.parametrize(
    ("boxes", "method"),
    [
        pytest.param([(40.0, 110.0, 400.0, 128.0)], "surya", id="over-two-lines"),
        pytest.param([(396.0, 108.0, 404.0, 126.0)], "surya", id="index-of-two-lines"),
        pytest.param([(396.0, 96.0, 404.0, 106.0)], "pdftext", id="index-of-one-line"),
        pytest.param(
            [(200.0, 94.0, 212.0, 106.0), (200.0, 110.0, 212.0, 120.0)],
            "surya",
            id="fraction-in-a-line",
        ),
        pytest.param([(30.0, 96.0, 42.0, 142.0)], "surya", id="upright-label"),
        pytest.param([(60.0, 100.0, 60.0, 138.0)], "pdftext", id="empty-frame"),
        pytest.param([(-60.0, 760.0, -20.0, 778.0)], "pdftext", id="past-the-edge"),
        pytest.param([(9000.0, 160.0, 9040.0, 178.0)], "surya", id="far-outside"),
    ],
)
def test_place_of_a_line_decides_the_page(
    engine: Loader, boxes: list[tuple[float, float, float, float]], method: str
) -> None:
    document = _Document(engine)
    frames = [_UPPER, _LOWER, *boxes]
    document.page(*[(_PRINTED, _SOUND)] * len(frames), boxes=frames)

    assert document.methods() == [method]


def test_frames_of_the_font_judge_the_overlap(engine: Loader) -> None:
    document = _Document(engine)
    document.page(*[(_PRINTED, _SOUND)] * 3, step=20.0)
    for line in document.page_lines[0]:
        x0, y0, x1, y1 = line.line.polygon.bbox
        line.frame = document.box((x0, y0 - 6.0, x1, y1 + 6.0))

    assert document.methods() == ["surya"]


@pytest.mark.parametrize(("step", "method"), [(14.0, "pdftext"), (12.0, "surya")])
def test_sideways_lines_may_touch_by_the_sides_of_their_frames(
    engine: Loader, step: float, method: str
) -> None:
    boxes = [(40.0 + step * i, 100.0, 58.0 + step * i, 500.0) for i in range(3)]
    document = _Document(engine)
    document.page(*[(_PRINTED, _SOUND)] * 3, boxes=boxes)
    for line in document.page_lines[0]:
        line.sideways = True

    assert document.methods() == [method]


_TOUCHING = [(40.0, 100.0 + 14.0 * i, 400.0, 118.0 + 14.0 * i) for i in range(3)]
_CLEAR = [(40.0, 100.0 + 20.0 * i, 400.0, 118.0 + 20.0 * i) for i in range(3)]


def test_touching_lines_send_only_a_scan_page_to_ocr(engine: Loader) -> None:
    document = _Document(engine)
    for boxes, scan in [
        (_TOUCHING, False),
        (_TOUCHING, True),
        (_CLEAR, False),
        (_CLEAR, True),
    ]:
        document.page(*[(_PRINTED, _SOUND)] * 3, boxes=boxes, scan=scan)

    assert document.methods() == ["pdftext", "surya", "pdftext", "pdftext"]


def test_font_frames_do_not_judge_a_scan_page(engine: Loader) -> None:
    document = _Document(engine)
    for scan in (False, True):
        document.page(*[(_PRINTED, _SOUND)] * 3, boxes=_CLEAR, scan=scan)
    for line in [*document.page_lines[0], *document.page_lines[1]]:
        x0, y0, x1, y1 = line.line.polygon.bbox
        line.frame = document.box((x0, y0 - 6.0, x1, y1 + 6.0))

    assert document.methods() == ["surya", "pdftext"]


@pytest.mark.parametrize(
    ("block", "method"),
    [
        ("Text", "surya"),
        ("Table", "surya"),
        ("Equation", "pdftext"),
        ("Picture", "pdftext"),
        ("PageHeader", "pdftext"),
    ],
)
def test_page_whose_output_loses_a_symbol_goes_to_ocr(
    engine: Loader, block: str, method: str
) -> None:
    document = _Document(engine)
    document.page((_PRINTED, _SOUND), block=block)
    document.page((_PRINTED, _SOUND))
    document.lost_symbols = {0: [[200.0, 100.0, 206.0, 118.0]], 1: []}

    assert document.methods() == [method, "pdftext"]


def test_lost_symbol_stays_lost_without_ocr(engine: Loader) -> None:
    document = _Document(engine)
    document.page((_PRINTED, _SOUND))
    document.lost_symbols = {0: [[200.0, 100.0, 206.0, 118.0]]}

    assert document.methods(disable_ocr=True) == ["pdftext"]


def test_disabled_ocr_reads_nothing(engine: Loader) -> None:
    document = _Document(engine)
    document.page((_shift(_PRINTED), _BROKEN))

    assert document.methods(disable_ocr=True) == ["pdftext"]
    assert document.reader.calls == []


def test_call_of_the_recognition_model(engine: Loader) -> None:
    document = _Document(engine)
    document.page((_PRINTED, _SOUND), (_shift(_PRINTED), _BROKEN))
    document.page((_PRINTED, _SOUND))

    document.methods(recognition_batch_size=3)

    (call,) = document.reader.calls
    assert call["disable_tqdm"] is True
    assert call["recognition_batch_size"] == 3
    assert call["max_tokens"] == 256
    sizes = [image.size for image in call["images"]]
    assert sizes == [(1200, 1600), (1200, 1600)]
    first, second = ([page[0] for page in polygons] for polygons in call["polygons"])
    assert first[0] == second[0] == [80.0, 200.0]


class _ReaderByLine(_Reader):
    """Reads the text that stands at the top of each polygon."""

    def __init__(self, printed: dict[tuple[int, float], str]) -> None:
        super().__init__()
        self.printed = printed

    def __call__(self, **kwargs: Any) -> list[Any]:
        return [
            SimpleNamespace(
                text_lines=[
                    SimpleNamespace(
                        text=self.printed[image.getpixel((0, 0))[0], polygon[0][1]],
                        cut=False,
                    )
                    for polygon in page
                ]
            )
            for image, page in zip(kwargs["images"], kwargs["polygons"], strict=True)
        ]


def test_each_reading_meets_its_own_line(engine: Loader) -> None:
    document = _Document(engine)
    texts = {
        (page, 200.0 + 60 * line): f"line {word} of the invented report"
        for page, line, word in [
            (0, 0, "alpha"),
            (0, 1, "bravo"),
            (1, 0, "charlie"),
            (1, 1, "delta"),
        ]
    }
    for page in (0, 1):
        document.page(
            *[(text, _SOUND) for (at, _), text in texts.items() if at == page]
        )
        document.pages[page].highres_image.putpixel((0, 0), (page, 0, 0))
    fonts = engine("marker.builders.layer_fonts")
    lines = [
        line
        for page in (1, 0)
        for line in fonts.usable_lines(document.pages[page], document.page_lines[page])
    ]
    lines = [lines[0], lines[2], lines[1], lines[3]]
    builder = engine("marker.builders.line").LineBuilder(
        detection_model=document.detector, recognition_model=_ReaderByLine(texts)
    )
    source = engine("marker.schema.document").Document(
        filepath="invented.pdf", pages=document.pages
    )

    assert builder.read_layer_lines(source, lines) == [line.text for line in lines]


_SYMBOL = "Invented-Symbol"
_MIXED = [("The invented pump lifts w", _SOUND), ("a", _SYMBOL)]


def _misread(document: _Document) -> list[set[str]]:
    return [page.misread_fonts for page in document.pages]


def test_font_with_wrong_letters_leaves_its_page_on_the_layer(engine: Loader) -> None:
    document = _Document(engine)
    # The reading of each line holds an `x` nowhere.
    document.page((_PRINTED, _SOUND), [("The invented pump", _SOUND), ("x", _SYMBOL)])
    document.page((_PRINTED, _SOUND))

    assert document.methods() == ["pdftext", "pdftext"]
    assert _misread(document) == [{_SYMBOL}, {_SYMBOL}]


def test_font_with_right_letters_has_no_mark(engine: Loader) -> None:
    document = _Document(engine)
    document.page((_PRINTED, _SOUND), _MIXED)

    assert document.methods() == ["pdftext"]
    assert _misread(document) == [set()]


def test_judged_font_is_not_read_by_its_letters(engine: Loader) -> None:
    document = _Document(engine)
    document.page((_PRINTED, _SOUND), [("x", _SOUND), ("12", "Digits")])

    document.methods()

    assert len(document.reader.calls) == 1


@pytest.mark.parametrize("block", ["PageHeader", "PageFooter"])
def test_letters_of_a_header_or_a_footer_are_not_read(
    engine: Loader, block: str
) -> None:
    document = _Document(engine)
    document.page([("The invented pump", _SOUND), ("x", _SYMBOL)], block=block)

    assert document.methods() == ["pdftext"]
    assert document.reader.calls == []
    assert _misread(document) == [set()]


def test_letters_of_a_page_for_ocr_need_no_verdict(engine: Loader) -> None:
    mixed = [("The invented pump", _SOUND), ("x", _SYMBOL)]
    document = _Document(engine)
    document.page(*[mixed] * 4, step=2.0)

    assert document.methods() == ["surya"]
    assert document.reader.calls == []
    assert _misread(document) == [set()]


def test_letters_of_a_scan_page_need_no_verdict(engine: Loader) -> None:
    document = _Document(engine)
    document.page([(_PRINTED, _SOUND), ("x", _SYMBOL)], scan=True)

    assert document.methods() == ["pdftext"]
    assert _misread(document) == [set()]


def test_disabled_ocr_marks_no_font(engine: Loader) -> None:
    document = _Document(engine)
    document.page([("The invented pump", _SOUND), ("x", _SYMBOL)])

    assert document.methods(disable_ocr=True) == ["pdftext"]
    assert document.reader.calls == []
