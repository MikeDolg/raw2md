"""The table cells that the recognition model does not read, and the rule glyphs.

A cell crop with no ink but the rules of the table, a fill, and specks is
blank: the model would invent text on it. Faint text and a short dash stay
ink, on white and on a fill. A rule that the model reads as a bar at the edge
of a line of a cell goes; a bar inside a formula or between values stays.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image, ImageDraw

from ._helpers import Loader

_SIZE = (180, 44)


def _ruled_cell() -> Image.Image:
    """A white cell crop with the rules of the table on its top and left sides."""
    image = Image.new("RGB", _SIZE, "white")
    draw = ImageDraw.Draw(image)
    draw.line([(0, 1), (_SIZE[0] - 1, 1)], fill="black", width=2)
    draw.line([(1, 0), (1, _SIZE[1] - 1)], fill="black", width=2)
    return image


def _digits(image: Image.Image, gray: int, top: int = 12, bottom: int = 32) -> None:
    """Strokes in the shape of `17`, as a value of the cell."""
    draw = ImageDraw.Draw(image)
    color = (gray, gray, gray)
    draw.line([(80, top), (80, bottom)], fill=color, width=2)
    draw.line([(92, top), (104, top)], fill=color, width=2)
    draw.line([(104, top), (96, bottom)], fill=color, width=2)


def _blank(engine: Loader, image: Image.Image) -> bool:
    result: bool = engine("marker.utils.image").is_blank_cell(image)
    return result


def test_cell_of_rules_alone_is_blank(engine: Loader) -> None:
    image = _ruled_cell()

    assert not engine("marker.utils.image").is_blank_image(image)
    assert _blank(engine, image)


def test_cell_with_a_fill_is_blank(engine: Loader) -> None:
    image = _ruled_cell()
    ImageDraw.Draw(image).rectangle((3, 22, _SIZE[0], _SIZE[1]), fill=(150, 200, 220))

    assert _blank(engine, image)


def _filled_cell(fill: int) -> Image.Image:
    """A cell crop under a fill, with a rule of the table on its top side."""
    image = Image.new("RGB", _SIZE, (fill, fill, fill))
    ImageDraw.Draw(image).line([(0, 1), (_SIZE[0] - 1, 1)], fill="black", width=2)
    return image


def test_fill_of_the_next_column_beside_a_blank_cell_is_blank(engine: Loader) -> None:
    # Gray rules meet at the edge of the fill, where a local threshold breaks
    # the rule across the crop into pieces shorter than the crop.
    image = Image.new("RGB", _SIZE, "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, 49, _SIZE[1] - 1), fill=(210, 210, 210))
    rule = (170, 170, 170)
    draw.line([(50, 0), (50, _SIZE[1] - 1)], fill=rule, width=2)
    draw.line([(0, 3), (_SIZE[0] - 1, 3)], fill=rule, width=2)

    assert _blank(engine, image)


def test_faint_value_on_a_fill_is_not_blank(engine: Loader) -> None:
    image = _filled_cell(180)
    _digits(image, 120)

    assert not _blank(engine, image)


def test_dash_on_a_fill_is_not_blank(engine: Loader) -> None:
    image = _filled_cell(210)
    ImageDraw.Draw(image).line([(70, 22), (110, 22)], fill=(60, 60, 60), width=2)

    assert not _blank(engine, image)


def test_light_value_on_a_dark_fill_is_not_blank(engine: Loader) -> None:
    image = Image.new("RGB", _SIZE, (50, 50, 60))
    _digits(image, 240)

    assert not _blank(engine, image)


def test_dark_fill_with_a_light_rule_is_blank(engine: Loader) -> None:
    image = Image.new("RGB", _SIZE, (50, 50, 60))
    ImageDraw.Draw(image).line([(0, 1), (_SIZE[0] - 1, 1)], fill="white", width=2)

    assert _blank(engine, image)


def test_cell_with_a_speck_is_blank(engine: Loader) -> None:
    image = _ruled_cell()
    ImageDraw.Draw(image).point((60, 20), fill="black")

    assert _blank(engine, image)


@pytest.mark.parametrize("gray", [0, 170])
def test_cell_with_a_value_is_not_blank(engine: Loader, gray: int) -> None:
    image = _ruled_cell()
    _digits(image, gray)

    assert not _blank(engine, image)


def test_value_that_touches_the_edge_is_not_a_rule(engine: Loader) -> None:
    # The strokes run from row 4 to the bottom edge: 90% of the crop height.
    image = _ruled_cell()
    _digits(image, 0, top=4, bottom=_SIZE[1] - 1)

    assert not _blank(engine, image)


def test_short_dash_is_not_a_rule(engine: Loader) -> None:
    image = _ruled_cell()
    ImageDraw.Draw(image).line([(70, 22), (110, 22)], fill="black", width=2)

    assert not _blank(engine, image)


@pytest.mark.parametrize(
    ("read", "kept"),
    [
        ("| 58", "58"),
        ("12.5 |", "12.5"),
        ("| v |", "v"),
        ("||", ""),
        (chr(0xFF5C) + "invented value", "invented value"),
        ("a | b", "a | b"),
        ("|r|", "|r|"),
        ("|58|", "58"),
        ("<math>\\left|x\\right|</math>", "<math>\\left|x\\right|</math>"),
    ],
)
def test_rule_glyph_at_the_edge_of_a_read_goes(
    engine: Loader, read: str, kept: str
) -> None:
    processor = engine("marker.processors.table").TableProcessor
    assert processor.strip_edge_rules(read) == kept


class _Model:
    """Returns one raw read per polygon and records the polygons."""

    def __init__(self, engine: Loader, read: str) -> None:
        self.schema = engine("surya.recognition.schema")
        self.read = read
        self.polygons: list[Any] = []
        self.disable_tqdm = False

    def __call__(self, **kwargs: Any) -> list[Any]:
        self.polygons.append(kwargs["polygons"])
        return [
            self.schema.OCRResult(
                text_lines=[
                    self.schema.TextLine(text=self.read, polygon=polygon, chars=[])
                    for polygon in page
                ],
                image_bbox=[0, 0, 400, 100],
            )
            for page in kwargs["polygons"]
        ]


def _cell(engine: Loader, x0: int, cell_id: int) -> Any:
    x1, y1 = x0 + _SIZE[0], _SIZE[1]
    return engine("surya.table_rec.schema").TableCell(
        polygon=[[x0, 0], [x1, 0], [x1, y1], [x0, y1]],
        row_id=0,
        col_id=cell_id,
        colspan=1,
        rowspan=1,
        within_row_id=0,
        cell_id=cell_id,
        is_header=False,
    )


def test_blank_cell_is_not_read_and_a_read_loses_its_rules(engine: Loader) -> None:
    table = Image.new("RGB", (2 * _SIZE[0], _SIZE[1]), "white")
    table.paste(_ruled_cell(), (0, 0))
    valued = _ruled_cell()
    _digits(valued, 0)
    table.paste(valued, (_SIZE[0], 0))
    cells = [_cell(engine, 0, 0), _cell(engine, _SIZE[0], 1)]
    model = _Model(engine, "| 17")
    processor = engine("marker.processors.table").TableProcessor(model, None, None)
    processor.needs_ocr = lambda tables, blocks: (tables, [cells], [0])

    processor.assign_ocr_lines([SimpleNamespace(cells=cells)], [{"table_image": table}])

    assert len(model.polygons[0][0]) == 1
    assert [cell.text_lines for cell in cells] == [[{"text": ""}], [{"text": "17"}]]
