"""A contents without a sound text layer becomes a nested list.

The tests draw each printed row as a run of bars, one bar per character. The
text detector finds the rows of the drawing, and the recognition model knows
the text of each row by its bars.
"""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from PIL import Image, ImageDraw

from ._helpers import Loader

_WIDTH = 1000
_CHAR = 10
_ROW = 40
_HEIGHT = 20
_RIGHT = 900

Row = tuple[int, str, str]
Box = tuple[int, int, int, int]


def _runs(on: np.ndarray) -> list[tuple[int, int]]:
    edges = np.flatnonzero(np.diff(np.concatenate([[0], on.astype(int), [0]])))
    return [(int(a), int(b)) for a, b in zip(edges[::2], edges[1::2], strict=True)]


class _Paper:
    """A page of printed rows, its detector, and its recognition model.

    `detected` tells which rows the detector finds, and `answer` changes the
    read of a band; it gets the rows of the band and the sound read.
    """

    def __init__(self, engine: Loader, height: int = 1200) -> None:
        self.engine = engine
        self.image = Image.new("RGB", (_WIDTH, height), "white")
        self.texts: dict[bytes, str] = {}
        self.bands: list[list[str]] = []
        self.detected: Callable[[str], bool] = lambda text: True
        self.answer: Callable[[list[str], str], tuple[str, bool]] = lambda _, text: (
            text,
            False,
        )
        self.disable_tqdm = False

    def rows(self, *rows: Row, top: int = 10, left: int = 0) -> None:
        """Print rows given as the left edge, the title, and the page.

        A title that opens with `+` goes on with the entry of the row above.
        """
        draw = ImageDraw.Draw(self.image)
        for idx, (indent, title, page) in enumerate(rows):
            y = top + idx * _ROW
            text = title.removeprefix("+")
            for start, part in (
                (left + indent, text),
                (left + _RIGHT - len(page) * _CHAR, page),
            ):
                for i, char in enumerate(part):
                    if char == " ":
                        continue
                    tall = _HEIGHT if i == 0 else 8 + ord(char) % (_HEIGHT - 7)
                    x = start + i * _CHAR
                    draw.rectangle([x, y + _HEIGHT - tall, x + 4, y + _HEIGHT - 1], 0)
            printed = np.asarray(self.image)[y : y + _HEIGHT, :, 0] == 0
            read = " ".join(part for part in (title, page) if part)
            self.texts[self.sign(printed)] = read

    @staticmethod
    def sign(printed: np.ndarray) -> bytes:
        columns = np.flatnonzero(printed.any(axis=0))
        return bytes(printed[:, columns[0] : columns[-1] + 1].tobytes())

    def printed(self, image: Image.Image) -> list[tuple[int, int, str]]:
        """The top, the bottom, and the text of each known row of the image."""
        ink = np.asarray(image)[:, :, 0] == 0
        found = []
        for top, bottom in _runs(ink.any(axis=1)):
            text = self.texts.get(self.sign(ink[top:bottom]))
            if text is not None:
                found.append((top, bottom, text))
        return found

    def detect(self, images: list[Image.Image]) -> list[Any]:
        return [
            SimpleNamespace(
                bboxes=[
                    SimpleNamespace(bbox=[int(left), top, int(right) + 1, bottom])
                    for top, bottom, text in self.printed(image)
                    if self.detected(text)
                    for columns in [np.asarray(image)[top:bottom, :, 0] == 0]
                    for left, right in [
                        np.flatnonzero(columns.any(axis=0))[[0, -1]],
                    ]
                ]
            )
            for image in images
        ]

    def read(self, images: list[Image.Image], polygons: Any, **_: Any) -> list[Any]:
        schema = self.engine("surya.recognition.schema")
        results = []
        for image, ((corners,)) in zip(images, polygons, strict=True):
            (x0, y0), _, (x1, y1), _ = corners
            band = image.crop((int(x0), int(y0), int(x1), int(y1)))
            rows = [text for *_, text in self.printed(band)]
            self.bands.append(rows)
            text, cut = self.answer(rows, "\n\n".join(rows).replace("\n\n+", " "))
            line = schema.TextLine(text=text, cut=cut, polygon=corners, chars=[])
            results.append(schema.OCRResult(text_lines=[line], image_bbox=[0, 0, 1, 1]))
        return results

    def convert(self, *boxes: Box, texts: tuple[Box, ...] = ()) -> Any:
        """The document with a contents block in each box and stray text blocks."""
        blocks = self.engine("marker.schema.blocks")
        box = self.engine("marker.schema.polygon").PolygonBox.from_bbox
        page = self.engine("marker.schema.groups.page").PageGroup(
            polygon=box([0, 0, *self.image.size]),
            page_id=0,
            structure=[],
            text_extraction_method="surya",
            lowres_image=self.image,
            highres_image=self.image,
        )
        for block_class, frames in (
            (blocks.TableOfContents, boxes or [(0, 0, *self.image.size)]),
            (blocks.Text, texts),
        ):
            for frame in frames:
                block = block_class(polygon=box(list(frame)), page_id=0)
                page.add_full_block(block)
                page.add_structure(block)
        document = self.engine("marker.schema.document").Document(
            filepath="invented.pdf", pages=[page]
        )
        model = _Model(self.read)
        detector = _Model(self.detect)
        processor = self.engine("marker.processors.contents").ContentsProcessor
        processor(model, detector, {})(document)
        return document

    def markdown(self, *boxes: Box) -> list[str]:
        render = self.engine("marker.renderers.markdown").MarkdownRenderer({})
        text = render(self.convert(*boxes)).markdown
        return [line for line in text.split("\n") if line.strip()]

    def entries(self, *boxes: Box) -> list[list[str]]:
        """The entries of each block, in the order of the page."""
        return [
            [entry.html for entry in block.entries]
            for block in self.convert(*boxes).pages[0].children
        ]


class _Model:
    def __init__(self, call: Callable[..., Any]) -> None:
        self.call = call
        self.disable_tqdm = False

    def __call__(self, **kwargs: Any) -> Any:
        return self.call(**kwargs)


@pytest.fixture
def paper(engine: Loader) -> _Paper:
    return _Paper(engine)


def _many(count: int) -> list[Row]:
    return [
        (0, f"Section {chr(65 + i)} of the pumps and their rotors", str(i + 10))
        for i in range(count)
    ]


def _titles(rows: list[Row]) -> list[str]:
    return [f"{title} {page}" for _, title, page in rows]


def test_section_numbers_and_indents_give_the_depth(paper: _Paper) -> None:
    paper.rows(
        (0, "1 Pumps", "5"),
        (30, "1.1 Rotors", "6"),
        (60, "Blades", "7"),
        (30, "1.2 Housings", "9"),
        (0, "Index", "12"),
    )

    assert paper.markdown() == [
        "- 1 Pumps 5",
        "  - 1.1 Rotors 6",
        "    - Blades 7",
        "  - 1.2 Housings 9",
        "- Index 12",
    ]


def test_wrapped_entry_takes_the_edge_of_its_first_row(paper: _Paper) -> None:
    paper.rows(
        (0, "Pumps", "5"),
        (40, "Rotors of the pumps that run in cold water and in", ""),
        (80, "+warm water of a basin", "6"),
        (40, "Housings", "9"),
        (0, "Valves", "12"),
    )

    assert paper.markdown() == [
        "- Pumps 5",
        "  - Rotors of the pumps that run in cold water and in warm water of a basin 6",
        "  - Housings 9",
        "- Valves 12",
    ]


def test_title_that_the_read_left_apart_joins(paper: _Paper) -> None:
    paper.rows(
        (0, "Pumps", "5"),
        (0, "Rotors of the pumps that run in salt-", ""),
        (40, "water", "6"),
        (0, "Valves", "12"),
        (0, "Seats of the valves,", ""),
        (40, "Gauges", "13"),
    )

    assert paper.markdown() == [
        "- Pumps 5",
        "- Rotors of the pumps that run in salt\N{SOFT HYPHEN}water 6",
        "- Valves 12",
        "- Seats of the valves, Gauges 13",
    ]


def test_heading_in_the_middle_stands_at_the_margin(paper: _Paper) -> None:
    paper.rows(
        (0, "Pumps", "5"),
        (420, "PART II", ""),
        (0, "Valves", "12"),
    )

    assert paper.markdown() == ["- Pumps 5", "- PART II", "- Valves 12"]


def test_long_contents_is_read_in_bands_of_whole_rows(paper: _Paper) -> None:
    rows = _many(28)
    paper.rows(*rows)

    assert paper.entries() == [_titles(rows)]
    assert len(paper.bands) == 2
    assert max(len(band) for band in paper.bands) <= 24
    assert [text for band in paper.bands for text in band] == _titles(rows)


def test_cut_read_is_read_again_in_halves(paper: _Paper) -> None:
    rows = _many(12)
    paper.rows(*rows)
    paper.answer = lambda band, text: (
        (text[:90], True) if len(band) > 6 else (text, False)
    )

    assert paper.entries() == [_titles(rows)]


def test_short_read_is_read_again_in_halves(paper: _Paper) -> None:
    rows = _many(12)
    paper.rows(*rows)
    paper.answer = lambda band, text: (text if len(band) < 4 else "Pumps . . .", False)

    assert paper.entries() == [_titles(rows)]


def test_short_read_stands_when_no_part_holds_more(paper: _Paper) -> None:
    paper.rows(*_many(6))
    paper.answer = lambda band, text: ("Pumps 5" if len(band) == 6 else "", False)

    assert paper.entries() == [["Pumps 5"]]


def test_comparison_sign_before_a_number_is_no_list_mark(engine: Loader) -> None:
    clean_entry = engine("marker.utils.contents_scan").clean_entry

    assert clean_entry("> 100 kN 3") == "> 100 kN 3"
    assert clean_entry("> Loads 3") == "Loads 3"


def test_cut_read_stands_when_its_parts_lost_rows(paper: _Paper) -> None:
    rows = _many(8)
    paper.rows(*rows)
    first = _titles(rows)[0]

    def answer(band: list[str], text: str) -> tuple[str, bool]:
        if len(band) == 8:
            return text[:90], True
        return ("Pumps 5" if band[0] == first else ""), False

    paper.answer = answer

    assert len(paper.entries()[0]) == 3


def test_single_row_with_a_short_read_ends_the_halving(paper: _Paper) -> None:
    paper.rows(*[(0, "Pumps and rotors " * 5 + chr(65 + i), "5") for i in range(4)])
    paper.answer = lambda band, text: ("P", False)

    assert paper.entries() == [["P"] * 4]
    # The block, its halves, and its rows, each once.
    assert len(paper.bands) == 7


def test_stamp_beside_a_few_words_makes_no_read_short(paper: _Paper) -> None:
    draw = ImageDraw.Draw(paper.image)
    for x in range(0, 200, 10):
        draw.rectangle([x, 10, x + 6, 29], 0)
    paper.rows((700, "Page", "5"), top=10)
    paper.answer = lambda band, text: ("503", False)

    assert paper.entries() == [["503"]]
    assert len(paper.bands) == 1


def test_underlines_take_no_part_in_the_text_measure(paper: _Paper) -> None:
    rows = _many(6)
    paper.rows(*rows)
    draw = ImageDraw.Draw(paper.image)
    for idx in range(6):
        y = 10 + idx * _ROW + _HEIGHT + 4
        draw.rectangle([0, y, _RIGHT, y + 1], 0)

    assert paper.entries() == [_titles(rows)]
    assert len(paper.bands) == 1


def test_row_that_the_detector_missed_keeps_its_indent(paper: _Paper) -> None:
    paper.rows(
        (0, "Pumps", "5"),
        (40, "Rotors", "6"),
        (0, "Valves and their seats", "9"),
        (40, "Gauges", "12"),
    )
    paper.detected = lambda text: not text.startswith("Valves")

    assert paper.markdown() == [
        "- Pumps 5",
        "  - Rotors 6",
        "- Valves and their seats 9",
        "  - Gauges 12",
    ]


def test_contents_without_detected_lines_is_read_whole(paper: _Paper) -> None:
    paper.rows((0, "Pumps", "5"), (40, "Rotors", "6"))
    paper.detected = lambda text: False

    assert paper.markdown() == ["- Pumps 5", "- Rotors 6"]


def test_blank_block_is_not_read_and_takes_no_text(paper: _Paper) -> None:
    document = paper.convert(texts=((10, 10, 200, 60),))

    contents, text = document.pages[0].children
    assert contents.entries == []
    assert paper.bands == []
    assert text.id in document.pages[0].structure


def test_text_block_inside_a_read_contents_goes(paper: _Paper) -> None:
    paper.rows((0, "Pumps", "5"), (40, "Rotors", "6"))

    document = paper.convert(texts=((10, 10, 200, 60),))

    contents, text = document.pages[0].children
    assert contents.id in document.pages[0].structure
    assert text.id not in document.pages[0].structure


@pytest.mark.parametrize("nested_first", [True, False])
def test_enclosing_block_reads_the_nested_one(
    paper: _Paper, nested_first: bool
) -> None:
    rows = _many(8)
    paper.rows(*rows)
    boxes: list[Box] = [(0, 80, _WIDTH, 200), (0, 0, _WIDTH, 400)]

    read = paper.entries(*(boxes if nested_first else boxes[::-1]))

    assert sorted(read) == [[], _titles(rows)]
    assert len(paper.bands) == 1


def test_one_of_two_near_equal_blocks_is_read(paper: _Paper) -> None:
    rows = _many(8)
    paper.rows(*rows)

    read = paper.entries((0, 0, 990, 400), (2, 2, _WIDTH, 398))

    assert sorted(read) == [[], _titles(rows)]
    assert len(paper.bands) == 1


def test_nested_block_is_read_when_the_enclosing_one_gives_nothing(
    paper: _Paper,
) -> None:
    rows = _many(8)
    paper.rows(*rows)
    nested = _titles(rows[2:5])
    paper.answer = lambda band, text: (text if band == nested else "", False)

    read = paper.entries((0, 80, _WIDTH, 200), (0, 0, _WIDTH, 400))

    assert read == [nested, []]


def test_row_of_two_overlapping_blocks_stays_in_the_first(paper: _Paper) -> None:
    rows = _many(8)
    paper.rows(*rows)

    read = paper.entries((0, 0, _WIDTH, 200), (0, 120, _WIDTH, 400))

    assert read == [_titles(rows[:5]), _titles(rows[5:])]


@pytest.mark.parametrize(
    ("read", "expected"),
    [
        ("Scope ... 3", "- Scope 3"),
        ("Scope...3", "- Scope 3"),
        ("Scope \N{HORIZONTAL ELLIPSIS}\N{HORIZONTAL ELLIPSIS}3", "- Scope 3"),
        ("Scope . . . . .", "- Scope"),
        ("May 5 ... Rotors", "- May 5 Rotors"),
        ("## 1. Scope 3", "- 1\\. Scope 3"),
        ("**Scope** 3", "- Scope 3"),
        ("- Scope 3", "- Scope 3"),
        ("Load < 5 & more 3", "- Load < 5 & more 3"),
        ("The factor \\(n\\) 47", "- The factor  $n$  47"),
        ("Seals etc. 3", "- Seals etc. 3"),
    ],
)
def test_read_of_an_entry_becomes_its_text(
    paper: _Paper, read: str, expected: str
) -> None:
    paper.rows((0, "Scope", "3"))
    paper.answer = lambda band, text: (read, False)

    assert paper.markdown() == [expected]


@pytest.mark.parametrize("method", ["pdftext", "surya"])
def test_page_with_a_wrong_layer_is_read_by_the_model(
    paper: _Paper, monkeypatch: pytest.MonkeyPatch, method: str
) -> None:
    paper.rows((0, "Pumps", "5"), (40, "Rotors", "6"))
    module = paper.engine("marker.processors.contents")
    page_class = paper.engine("marker.schema.groups.page").PageGroup
    char = {"char": "x", "bbox": [0, 0, 10, 10], "font": "Wrong"}
    line = {"text": "x", "bbox": [0, 0, 10, 10], "chars": [char]}
    monkeypatch.setattr(module, "table_output", lambda *_, **__: [[[line]]])
    build = page_class.__init__

    def init(self: Any, **kwargs: Any) -> None:
        kwargs |= {"text_extraction_method": method, "misread_fonts": {"Wrong"}}
        build(self, **kwargs)

    monkeypatch.setattr(page_class, "__init__", init)

    assert paper.entries() == [["Pumps 5", "Rotors 6"]]


def _scan_row(engine: Loader, image: Image.Image, *boxes: list[float]) -> Any:
    rows = engine("marker.utils.contents_scan").scan_rows(
        np.asarray(image), [list(box) for box in boxes]
    )
    assert len(rows) == 1
    return rows[0]


def test_picture_left_of_the_row_is_no_indent(engine: Loader, paper: _Paper) -> None:
    paper.rows((300, "Pumps", "5"), top=100)
    ImageDraw.Draw(paper.image).arc([0, 20, 200, 400], 90, 270, 0, 6)

    row = _scan_row(engine, paper.image, [298, 98, 902, 122])

    assert row.left == 300


def test_title_that_the_detector_missed_gives_the_edge(
    engine: Loader, paper: _Paper
) -> None:
    paper.rows((300, "Pumps", "5"), top=100)

    row = _scan_row(engine, paper.image, [888, 98, 902, 122])

    assert row.left == 300


def test_tall_frame_over_two_rows_gives_two_rows(engine: Loader, paper: _Paper) -> None:
    paper.rows((0, "Pumps", "5"), (40, "Rotors", "6"), (0, "Valves", "7"))
    boxes = [[0, 8, 60, 32], [40, 48, 110, 72], [0, 88, 70, 112], [888, 8, 902, 72]]

    rows = engine("marker.utils.contents_scan").scan_rows(
        np.asarray(paper.image), boxes
    )

    assert [row.left for row in rows] == [0, 40, 0]
