"""The ink of a block that the text layer of its page leaves out."""

from __future__ import annotations

import types

import pytest
from PIL import Image, ImageDraw

from ._helpers import Loader

_BLOCK = [40.0, 40.0, 360.0, 80.0]


@pytest.fixture
def layer_ink(engine: Loader) -> types.ModuleType:
    return engine("marker.builders.layer_ink")


def _words(
    image: Image.Image, left: int, right: int, top: int = 50, fill: str = "black"
) -> None:
    """Short strokes in place of letters, 4 pixels of ink out of 8."""
    draw = ImageDraw.Draw(image)
    for x in range(left, right, 8):
        draw.rectangle((x, top, x + 3, top + 11), fill=fill)


def _page(fill: str = "white") -> Image.Image:
    return Image.new("RGB", (400, 200), fill)


def test_block_without_a_layer_is_left_out(layer_ink: types.ModuleType) -> None:
    image = _page()
    _words(image, 50, 350)

    ink = layer_ink.LayerInk(image, (400.0, 200.0))

    assert ink.is_left_out(_BLOCK)


def test_block_under_its_layer_is_not_left_out(layer_ink: types.ModuleType) -> None:
    image = _page()
    _words(image, 50, 350)

    ink = layer_ink.LayerInk(image, (400.0, 200.0))
    ink.cover([50.0, 50.0, 350.0, 62.0])

    assert not ink.is_left_out(_BLOCK)


@pytest.mark.parametrize(("layer_end", "left_out"), [(180, True), (220, False)])
def test_half_of_the_ink_decides(
    layer_ink: types.ModuleType, layer_end: int, left_out: bool
) -> None:
    image = _page()
    _words(image, 40, 360)

    ink = layer_ink.LayerInk(image, (400.0, 200.0))
    ink.cover([40.0, 50.0, float(layer_end), 62.0])

    assert ink.is_left_out(_BLOCK) is left_out


def test_list_marker_off_the_layer_does_not_count(layer_ink: types.ModuleType) -> None:
    image = _page()
    ImageDraw.Draw(image).ellipse((42, 52, 50, 60), fill="black")
    _words(image, 64, 350)

    ink = layer_ink.LayerInk(image, (400.0, 200.0))
    ink.cover([64.0, 50.0, 350.0, 62.0])

    assert not ink.is_left_out(_BLOCK)


@pytest.mark.parametrize(
    "rule",
    [(40, 70, 360, 74), (300, 40, 303, 80)],
    ids=["underline", "bar"],
)
def test_rule_is_not_ink(
    layer_ink: types.ModuleType, rule: tuple[int, int, int, int]
) -> None:
    image = _page()
    _words(image, 50, 90)
    ImageDraw.Draw(image).rectangle(rule, fill="black")

    ink = layer_ink.LayerInk(image, (400.0, 200.0))
    ink.cover([50.0, 50.0, 90.0, 62.0])

    assert not ink.is_left_out(_BLOCK)


def test_rule_alone_is_not_left_out(layer_ink: types.ModuleType) -> None:
    image = _page()
    ImageDraw.Draw(image).rectangle((40, 60, 360, 62), fill="black")

    assert not layer_ink.LayerInk(image, (400.0, 200.0)).is_left_out(_BLOCK)


def test_thick_bar_alone_is_not_left_out(layer_ink: types.ModuleType) -> None:
    image = _page()
    ImageDraw.Draw(image).rectangle((100, 50, 260, 69), fill="black")

    assert not layer_ink.LayerInk(image, (400.0, 200.0)).is_left_out(_BLOCK)


def test_light_print_on_a_dark_fill_counts(layer_ink: types.ModuleType) -> None:
    image = _page("#203040")
    _words(image, 50, 350, fill="white")

    assert layer_ink.LayerInk(image, (400.0, 200.0)).is_left_out(_BLOCK)


@pytest.mark.parametrize(
    "box",
    [_BLOCK, [40.0, 40.0, 40.0, 40.0], [500.0, 300.0, 600.0, 400.0]],
    ids=["blank", "empty", "off-the-page"],
)
def test_block_without_ink_is_not_left_out(
    layer_ink: types.ModuleType, box: list[float]
) -> None:
    image = _page()
    ImageDraw.Draw(image).rectangle((100, 60, 102, 62), fill="black")

    assert not layer_ink.LayerInk(image, (400.0, 200.0)).is_left_out(box)


def test_boxes_are_in_the_units_of_the_page(layer_ink: types.ModuleType) -> None:
    image = _page()
    _words(image, 50, 350)

    ink = layer_ink.LayerInk(image, (200.0, 100.0))
    half = [value / 2 for value in _BLOCK]
    assert ink.is_left_out(half)

    ink.cover([25.0, 25.0, 175.0, 31.0])
    assert not ink.is_left_out(half)
