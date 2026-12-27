"""A line box takes the printed sign that stands left of it on a page."""

from __future__ import annotations

import types
from collections.abc import Callable

import numpy as np
import pytest
from PIL import Image, ImageDraw

from ._helpers import Loader

Box = tuple[float, float, float, float]

# The line under test, and plain lines below it that set the usual height.
LINE: Box = (100, 100, 300, 124)
LINES: list[Box] = [(100, y, 500, y + 20) for y in (200, 230, 260, 290)]


@pytest.fixture
def signs(engine: Loader) -> types.ModuleType:
    return engine("surya.detection.signs")


def _integral(draw: ImageDraw.ImageDraw, x: int, y: int, height: int = 26) -> None:
    """An integral sign 9 px wide with its top left corner at (x, y)."""
    end = y + height - 1
    points = [(x + 8, y), (x + 5, y), (x + 4, y + 3), (x + 4, end - 3), (x + 3, end)]
    draw.line([*points, (x, end)], fill=0, width=2)


def _lefts(
    module: types.ModuleType,
    paint: Callable[[ImageDraw.ImageDraw], None],
    *boxes: Box,
) -> list[float]:
    """The left sides of the boxes after the rule; the plain lines never move."""
    image = Image.new("L", (600, 400), 255)
    draw = ImageDraw.Draw(image)
    every = [*boxes, *LINES]
    for x0, y0, x1, y1 in every:
        draw.rectangle((x0 + 12, y0 + 5, x1 - 4, y1 - 5), fill=0)
    paint(draw)
    quads = np.array([[[a, b], [c, b], [c, d], [a, d]] for a, b, c, d in every], float)

    moved = module.take_signs(np.asarray(image), quads)

    # Only a left side can move.
    assert (moved[:, 1:3] == quads[:, 1:3]).all()
    assert (moved[:, :, 1] == quads[:, :, 1]).all()
    assert (moved[len(boxes) :] == quads[len(boxes) :]).all()
    return [float(quad[:, 0].min()) for quad in moved[: len(boxes)]]


def test_a_box_takes_the_sign_left_of_it(signs: types.ModuleType) -> None:
    (left,) = _lefts(signs, lambda draw: _integral(draw, 88, 99), LINE)

    assert 84 <= left <= 88


def test_a_sign_that_the_box_edge_cuts_comes_whole(signs: types.ModuleType) -> None:
    (left,) = _lefts(signs, lambda draw: _integral(draw, 95, 99), LINE)

    assert 91 <= left <= 95


def test_a_formula_number_keeps_its_own_box(signs: types.ModuleType) -> None:
    number = (40.0, 102.0, 84.0, 122.0)

    lefts = _lefts(signs, lambda draw: _integral(draw, 88, 99), number, LINE)

    assert lefts[0] == 40
    assert 84 <= lefts[1] <= 88


def test_a_sign_behind_a_sign_comes_too(signs: types.ModuleType) -> None:
    def paint(draw: ImageDraw.ImageDraw) -> None:
        _integral(draw, 88, 99)
        _integral(draw, 75, 99)

    (left,) = _lefts(signs, paint, LINE)

    assert 71 <= left <= 75


def test_ink_of_the_next_column_stays_out(signs: types.ModuleType) -> None:
    (left,) = _lefts(signs, lambda draw: _integral(draw, 78, 99), LINE)

    assert left == 100


@pytest.mark.parametrize(("top", "bottom"), [(20, 380), (98, 126)])
def test_a_printed_rule_stays_out(
    signs: types.ModuleType, top: int, bottom: int
) -> None:
    (left,) = _lefts(
        signs, lambda draw: draw.rectangle((94, top, 95, bottom), fill=0), LINE
    )

    assert left == 100


def test_small_ink_stays_out(signs: types.ModuleType) -> None:
    (left,) = _lefts(
        signs, lambda draw: draw.rectangle((90, 106, 96, 114), fill=0), LINE
    )

    assert left == 100


def test_a_clean_margin_moves_nothing(signs: types.ModuleType) -> None:
    assert _lefts(signs, lambda draw: None, LINE) == [100]


def test_a_box_ends_at_the_page_edge(signs: types.ModuleType) -> None:
    line = (10.0, 100.0, 300.0, 124.0)

    (left,) = _lefts(signs, lambda draw: _integral(draw, 0, 99), line)

    assert left == 0


def test_the_integral_of_a_split_fraction_goes_to_the_numerator(
    signs: types.ModuleType,
) -> None:
    numerator, denominator = (100.0, 100.0, 160.0, 114.0), (100.0, 115.0, 160.0, 129.0)

    lefts = _lefts(
        signs, lambda draw: _integral(draw, 88, 100, 28), numerator, denominator
    )

    assert 84 <= lefts[0] <= 88
    assert lefts[1] == 100


def test_the_frame_beside_a_turned_line_stays_out(signs: types.ModuleType) -> None:
    turned = (100.0, 10.0, 120.0, 180.0)

    (left,) = _lefts(signs, lambda draw: _integral(draw, 80, 20, 150), turned)

    assert left == 100


def test_light_print_on_a_dark_page_counts(signs: types.ModuleType) -> None:
    image = Image.new("L", (600, 400), 0)
    draw = ImageDraw.Draw(image)
    draw.line([(96, 99), (92, 102), (92, 121), (88, 124)], fill=255, width=2)
    quads = np.array([[[100, 100], [300, 100], [300, 124], [100, 124]]], float)

    moved = signs.take_signs(np.asarray(image), quads)

    assert 84 <= moved[0, 0, 0] <= 88


def test_a_turned_page_moves_nothing(signs: types.ModuleType) -> None:
    image = Image.new("L", (600, 400), 255)
    _integral(ImageDraw.Draw(image), 88, 20, 150)
    quads = np.array(
        [[[x, 10], [x + 20, 10], [x + 20, 210], [x, 210]] for x in (100, 140, 180)],
        float,
    )

    assert (signs.take_signs(np.asarray(image), quads) == quads).all()


@pytest.mark.parametrize("fall", [8, -8])
def test_a_slanted_box_covers_all_that_it_covered(
    signs: types.ModuleType, fall: int
) -> None:
    image = Image.new("L", (600, 400), 255)
    _integral(ImageDraw.Draw(image), 88, 99)
    quad = [[100, 100], [200, 100 + fall], [200, 124 + fall], [100, 124]]

    ((top_left, _, _, bottom_left),) = signs.take_signs(
        np.asarray(image), np.array([quad], float)
    ).tolist()

    reach = 100 - top_left[0]
    assert reach > 0
    # The corner moves along its edge, or stays higher or lower than that.
    assert top_left[1] == min(100, 100 - fall / 100 * reach)
    assert bottom_left[1] == max(124, 124 - fall / 100 * reach)


def test_a_slanted_box_keeps_its_right_side(signs: types.ModuleType) -> None:
    image = Image.new("L", (600, 400), 255)
    _integral(ImageDraw.Draw(image), 88, 99)
    quad = [[101, 102], [299, 98], [300, 122], [102, 126]]

    ((top_left, top_right, bottom_right, bottom_left),) = signs.take_signs(
        np.asarray(image), np.array([quad], float)
    ).tolist()

    assert [top_right, bottom_right] == quad[1:3]
    assert top_left[0] == bottom_left[0] <= 88
    assert top_left[1] == 102
    assert bottom_left[1] == pytest.approx(126 + 4 / 198 * (102 - bottom_left[0]))


def test_a_page_without_boxes_has_none(signs: types.ModuleType) -> None:
    empty = np.zeros((0, 4, 2))

    assert signs.take_signs(np.full((50, 50), 255, np.uint8), empty) is empty
