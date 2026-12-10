"""The PP-DocLayoutV4 predictor maps, joins, and drops the boxes of a page."""

from __future__ import annotations

import contextlib
import sys
import types
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import pytest
from PIL import Image

from ._helpers import Loader

_Box = tuple[float, float, float, float]

_TEXT: _Box = (50.0, 100.0, 550.0, 200.0)
_EQUATION: _Box = (150.0, 300.0, 400.0, 340.0)
_NUMBER: _Box = (480.0, 305.0, 520.0, 335.0)
_TABLE: _Box = (50.0, 400.0, 550.0, 700.0)


def _raw(engine: Loader, label: str, box: _Box, order: int, score: float = 0.9) -> Any:
    x0, y0, x1, y1 = box
    polygon = ((x0, y0), (x1, y0), (x1, y1), (x0, y1))
    return engine("surya.layout.v4").RawBox(label, score, box, polygon, order)


def _donor(engine: Loader, label: str, box: _Box, score: float = 0.9) -> Any:
    return engine("surya.layout.v4").DonorBox(label, score, box)


def _page(
    engine: Loader, raw: list[Any], donors: list[Any] | None = None
) -> list[tuple[str, int, list[float]]]:
    boxes = engine("surya.layout.v4").page_boxes(raw, donors or [])
    return [(box.label, box.position, box.bbox) for box in boxes]


@pytest.mark.parametrize(
    ("v4_class", "label"),
    [
        ("text", "Text"),
        ("abstract", "Text"),
        ("reference", "Text"),
        ("reference_content", "ListItem"),
        ("aside_text", "PageHeader"),
        ("header_image", "PageHeader"),
        ("number", "PageFooter"),
        ("footer_image", "PageFooter"),
        ("doc_title", "SectionHeader"),
        ("paragraph_title", "SectionHeader"),
        ("figure_title", "Caption"),
        ("content", "TableOfContents"),
        ("seal", "Picture"),
        ("chart", "Figure"),
        ("display_formula", "Equation"),
        ("vision_footnote", "Footnote"),
        ("algorithm", "Code"),
    ],
)
def test_class_maps_to_engine_label(engine: Loader, v4_class: str, label: str) -> None:
    assert _page(engine, [_raw(engine, v4_class, _TEXT, 0)]) == [
        (label, 0, list(_TEXT))
    ]


def test_inline_formula_gives_no_box(engine: Loader) -> None:
    raw = [_raw(engine, "inline_formula", _EQUATION, 0), _raw(engine, "text", _TEXT, 1)]
    assert _page(engine, raw) == [("Text", 1, list(_TEXT))]


def test_query_keeps_its_best_label_above_keep_score(engine: Loader) -> None:
    raw = [
        _raw(engine, "text", _TEXT, 0, score=0.5),
        _raw(engine, "paragraph_title", _TEXT, 0, score=0.7),
        _raw(engine, "image", _TABLE, 1, score=0.35),
    ]
    assert _page(engine, raw) == [("SectionHeader", 0, list(_TEXT))]


def test_boxes_follow_reading_order(engine: Loader) -> None:
    raw = [_raw(engine, "text", _TABLE, 7), _raw(engine, "paragraph_title", _TEXT, 2)]
    assert [label for label, _, _ in _page(engine, raw)] == ["SectionHeader", "Text"]


def test_formula_number_grows_equation_of_its_row(engine: Loader) -> None:
    raw = [
        _raw(engine, "display_formula", _EQUATION, 0),
        _raw(engine, "formula_number", _NUMBER, 1),
    ]
    boxes = engine("surya.layout.v4").page_boxes(raw, [])
    assert [(box.label, box.bbox) for box in boxes] == [
        ("Equation", [150.0, 300.0, 520.0, 340.0])
    ]
    assert boxes[0].polygon == [
        [150.0, 300.0],
        [520.0, 300.0],
        [520.0, 340.0],
        [150.0, 340.0],
    ]


def _box(engine: Loader, label: str, box: _Box, position: int) -> Any:
    return engine("surya.layout.v4").PageBox(
        label, position, box, engine("surya.layout.v4")._rectangle(box), 0.9
    )


def test_formula_number_joins_nearest_equation(engine: Loader) -> None:
    left: _Box = (50.0, 300.0, 200.0, 340.0)
    boxes = [
        _box(engine, "Equation", left, 0),
        _box(engine, "Equation", _EQUATION, 1),
    ]
    number = _box(engine, "formula_number", _NUMBER, 2)
    result = engine("surya.layout.v4").attach_number(boxes, number)
    assert [(box.box, box.numbered) for box in result] == [
        (left, False),
        ((150.0, 300.0, 520.0, 340.0), True),
    ]


def test_formula_number_outside_equation_row_is_text(engine: Loader) -> None:
    below: _Box = (480.0, 360.0, 520.0, 390.0)
    raw = [
        _raw(engine, "display_formula", _EQUATION, 0),
        _raw(engine, "formula_number", below, 1),
    ]
    assert _page(engine, raw) == [
        ("Equation", 0, list(_EQUATION)),
        ("Text", 1, list(below)),
    ]


def test_formula_number_without_equation_is_text(engine: Loader) -> None:
    raw = [_raw(engine, "formula_number", _NUMBER, 3), _raw(engine, "text", _TEXT, 1)]
    assert _page(engine, raw) == [
        ("Text", 1, list(_TEXT)),
        ("Text", 3, list(_NUMBER)),
    ]


def test_box_inside_table_drops(engine: Loader) -> None:
    inside: _Box = (60.0, 410.0, 300.0, 500.0)
    # Half of this box lies outside the table.
    across: _Box = (60.0, 650.0, 300.0, 750.0)
    raw = [
        _raw(engine, "table", _TABLE, 0),
        _raw(engine, "text", inside, 1),
        _raw(engine, "text", across, 2),
    ]
    assert _page(engine, raw) == [
        ("Table", 0, list(_TABLE)),
        ("Text", 2, list(across)),
    ]


def test_equation_of_a_table_cell_does_not_take_one_outside_with_it(
    engine: Loader,
) -> None:
    cell: _Box = (60.0, 401.0, 300.0, 471.0)
    outside: _Box = (310.0, 385.0, 540.0, 421.0)
    raw = [
        _raw(engine, "table", _TABLE, 0),
        _raw(engine, "display_formula", cell, 1),
        _raw(engine, "display_formula", outside, 2),
    ]
    assert _page(engine, raw) == [
        ("Table", 0, list(_TABLE)),
        ("Equation", 2, list(outside)),
    ]


def test_table_inside_table_stays(engine: Loader) -> None:
    inner: _Box = (60.0, 410.0, 300.0, 500.0)
    raw = [_raw(engine, "table", _TABLE, 0), _raw(engine, "table", inner, 1)]
    assert [label for label, _, _ in _page(engine, raw)] == ["Table", "Table"]


@pytest.mark.parametrize(
    "empty", [(100.0, 100.0, 100.0, 200.0), (100.0, 100.0, 200.0, 100.0)]
)
def test_box_without_width_or_height_drops(engine: Loader, empty: _Box) -> None:
    raw = [_raw(engine, "text", empty, 0), _raw(engine, "text", _TEXT, 1)]
    assert _page(engine, raw) == [("Text", 1, list(_TEXT))]


def test_page_without_boxes_is_empty(engine: Loader) -> None:
    assert _page(engine, []) == []


# Two list items that together cover the text box _TEXT.
_ITEM_TOP: _Box = (50.0, 100.0, 550.0, 150.0)
_ITEM_BOTTOM: _Box = (50.0, 150.0, 550.0, 200.0)


@pytest.mark.parametrize(
    ("donor_class", "label"),
    [("list_item", "ListItem"), ("code", "Code"), ("form", "Form")],
)
def test_donor_box_covering_text_replaces_it(
    engine: Loader, donor_class: str, label: str
) -> None:
    item: _Box = (55.0, 105.0, 545.0, 195.0)
    raw = [_raw(engine, "text", _TEXT, 4)]
    page = engine("surya.layout.v4").page_boxes(
        raw, [_donor(engine, donor_class, item, score=0.8)]
    )
    assert [(box.label, box.position, box.bbox) for box in page] == [
        (label, 4, list(item))
    ]
    assert page[0].top_k == {label: 0.8}
    assert page[0].polygon == [
        [55.0, 105.0],
        [545.0, 105.0],
        [545.0, 195.0],
        [55.0, 195.0],
    ]


def test_lone_donor_box_covering_little_text_keeps_it(engine: Loader) -> None:
    # The item covers 60 % of the text box, under the share that replaces it.
    item: _Box = (50.0, 100.0, 550.0, 160.0)
    raw = [_raw(engine, "text", _TEXT, 0)]
    assert _page(engine, raw, [_donor(engine, "list_item", item)]) == [
        ("Text", 0, list(_TEXT))
    ]


def test_one_line_item_replaces_its_padded_text_box(engine: Loader) -> None:
    # The item covers 61 % of the text box; each margin is 3 of its height 10.
    text: _Box = (100.0, 100.0, 400.0, 116.0)
    item: _Box = (103.0, 103.0, 397.0, 113.0)
    raw = [_raw(engine, "text", text, 0)]
    assert _page(engine, raw, [_donor(engine, "list_item", item)]) == [
        ("ListItem", 0, list(item))
    ]


def test_item_with_a_line_outside_keeps_its_text_box(engine: Loader) -> None:
    # The text box goes on for a line of 12 under the item of height 10.
    text: _Box = (100.0, 100.0, 400.0, 128.0)
    item: _Box = (103.0, 103.0, 397.0, 113.0)
    raw = [_raw(engine, "text", text, 0)]
    assert _page(engine, raw, [_donor(engine, "list_item", item)]) == [
        ("Text", 0, list(text))
    ]


def test_code_and_form_count_from_a_lower_score_than_list_items(
    engine: Loader,
) -> None:
    upper: _Box = (50.0, 100.0, 550.0, 200.0)
    lower: _Box = (50.0, 300.0, 550.0, 400.0)
    raw = [_raw(engine, "text", upper, 0), _raw(engine, "text", lower, 1)]
    donors = [
        _donor(engine, "code", upper, score=0.5),
        _donor(engine, "list_item", lower, score=0.7),
    ]
    assert _page(engine, raw, donors) == [
        ("Code", 0, list(upper)),
        ("Text", 1, list(lower)),
    ]


def test_donor_boxes_split_text_top_to_bottom(engine: Loader) -> None:
    raw = [
        _raw(engine, "paragraph_title", (50.0, 40.0, 550.0, 80.0), 0),
        _raw(engine, "text", _TEXT, 1),
        _raw(engine, "text", _TABLE, 2),
    ]
    donors = [
        _donor(engine, "list_item", _ITEM_BOTTOM),
        _donor(engine, "list_item", _ITEM_TOP),
    ]
    assert _page(engine, raw, donors) == [
        ("SectionHeader", 0, [50.0, 40.0, 550.0, 80.0]),
        ("ListItem", 1, list(_ITEM_TOP)),
        ("ListItem", 1, list(_ITEM_BOTTOM)),
        ("Text", 2, list(_TABLE)),
    ]


def test_donor_box_goes_to_text_that_holds_most_of_it(engine: Loader) -> None:
    upper: _Box = (50.0, 100.0, 550.0, 160.0)
    lower: _Box = (50.0, 160.0, 550.0, 300.0)
    # 80 % of the item lies in the upper box, and it covers all of it.
    item: _Box = (50.0, 100.0, 550.0, 175.0)
    raw = [_raw(engine, "text", upper, 0), _raw(engine, "text", lower, 1)]
    assert _page(engine, raw, [_donor(engine, "list_item", item)]) == [
        ("ListItem", 0, list(item)),
        ("Text", 1, list(lower)),
    ]


# Two donor items, each inside one of the items _ITEM_TOP and _ITEM_BOTTOM.
_DONOR_ITEMS: list[_Box] = [(52.0, 101.0, 548.0, 149.0), (52.0, 151.0, 548.0, 199.0)]


def test_donor_boxes_go_to_the_item_boxes_inside_a_list_box(engine: Loader) -> None:
    # V4 gives the list as one text box and each item as another inside it.
    raw = [
        _raw(engine, "reference", _TEXT, 0),
        _raw(engine, "text", _ITEM_TOP, 1),
        _raw(engine, "text", _ITEM_BOTTOM, 2),
    ]
    donors = [_donor(engine, "list_item", item) for item in _DONOR_ITEMS]
    # The list box drops, or it would take the lines of its items.
    assert _page(engine, raw, donors) == [
        ("ListItem", 1, list(_DONOR_ITEMS[0])),
        ("ListItem", 2, list(_DONOR_ITEMS[1])),
    ]


def test_donor_boxes_inside_item_boxes_of_v4_drop(engine: Loader) -> None:
    raw = [
        _raw(engine, "reference", _TEXT, 0),
        _raw(engine, "reference_content", _ITEM_TOP, 1),
        _raw(engine, "reference_content", _ITEM_BOTTOM, 2),
    ]
    donors = [_donor(engine, "list_item", item) for item in _DONOR_ITEMS]
    assert _page(engine, raw, donors) == [
        ("ListItem", 1, list(_ITEM_TOP)),
        ("ListItem", 2, list(_ITEM_BOTTOM)),
    ]


@pytest.mark.parametrize(
    "item",
    [
        # Outside every box.
        (50.0, 750.0, 550.0, 790.0),
        # Half inside the text box.
        (50.0, 150.0, 550.0, 250.0),
        # Inside a box that is not text.
        (60.0, 300.0, 300.0, 330.0),
    ],
)
def test_donor_box_outside_text_drops(engine: Loader, item: _Box) -> None:
    raw = [
        _raw(engine, "text", _TEXT, 0),
        _raw(engine, "paragraph_title", (50.0, 290.0, 550.0, 340.0), 1),
    ]
    assert _page(engine, raw, [_donor(engine, "list_item", item)]) == [
        ("Text", 0, list(_TEXT)),
        ("SectionHeader", 1, [50.0, 290.0, 550.0, 340.0]),
    ]


@pytest.mark.parametrize(
    ("donor_class", "score"), [("list_item", 0.7), ("code", 0.35), ("table", 0.9)]
)
def test_donor_box_below_score_or_of_other_class_drops(
    engine: Loader, donor_class: str, score: float
) -> None:
    raw = [_raw(engine, "text", _TEXT, 0)]
    donors = [_donor(engine, donor_class, _TEXT, score=score)]
    assert _page(engine, raw, donors) == [("Text", 0, list(_TEXT))]


def test_donor_box_in_text_inside_table_drops(engine: Loader) -> None:
    inside: _Box = (60.0, 410.0, 300.0, 500.0)
    raw = [_raw(engine, "table", _TABLE, 0), _raw(engine, "text", inside, 1)]
    assert _page(engine, raw, [_donor(engine, "list_item", inside)]) == [
        ("Table", 0, list(_TABLE))
    ]


def test_donor_query_with_two_labels_is_one_part(engine: Loader) -> None:
    item: _Box = (60.0, 105.0, 300.0, 140.0)
    raw = [_raw(engine, "text", _TEXT, 0)]
    donors = [
        _donor(engine, "list_item", item, score=0.9),
        _donor(engine, "code", item, score=0.8),
    ]
    assert _page(engine, raw, donors) == [("Text", 0, list(_TEXT))]


def test_donor_boxes_of_one_item_are_one_part(engine: Loader) -> None:
    item: _Box = (55.0, 105.0, 545.0, 195.0)
    shifted: _Box = (55.0, 105.0, 545.0, 196.0)
    raw = [_raw(engine, "text", _TEXT, 0)]
    donors = [
        _donor(engine, "list_item", shifted, score=0.8),
        _donor(engine, "list_item", item, score=0.95),
    ]
    assert _page(engine, raw, donors) == [("ListItem", 0, list(item))]


def test_donor_box_without_a_text_box_does_not_displace_another(
    engine: Loader,
) -> None:
    # The higher score holds 0.65 of its height in the text box, so it has no
    # owner; the lower one holds 0.73 and stands for the text box.
    unowned: _Box = (50.0, 65.0, 550.0, 165.0)
    owned: _Box = (50.0, 73.0, 550.0, 173.0)
    raw = [_raw(engine, "text", _TEXT, 0)]
    donors = [
        _donor(engine, "list_item", unowned, score=0.95),
        _donor(engine, "list_item", owned, score=0.8),
    ]
    assert _page(engine, raw, donors) == [("ListItem", 0, list(owned))]


def test_donor_box_standing_in_table_drops(engine: Loader) -> None:
    # 70 % of the text box lies in the table, so it stays; the donor box
    # covers that part, replaces the text box, and lies wholly in the table.
    text: _Box = (60.0, 650.0, 300.0, 720.0)
    donor: _Box = (60.0, 650.0, 300.0, 700.0)
    raw = [_raw(engine, "table", _TABLE, 0), _raw(engine, "text", text, 1)]
    assert _page(engine, raw, [_donor(engine, "list_item", donor)]) == [
        ("Table", 0, list(_TABLE))
    ]


def test_empty_formula_number_does_not_grow_equation(engine: Loader) -> None:
    empty: _Box = (480.0, 320.0, 700.0, 320.0)
    raw = [
        _raw(engine, "display_formula", _EQUATION, 0),
        _raw(engine, "formula_number", empty, 1),
    ]
    assert _page(engine, raw) == [("Equation", 0, list(_EQUATION))]


_PARAGRAPH: _Box = (50.0, 100.0, 550.0, 200.0)
_FORMULA: _Box = (100.0, 250.0, 300.0, 280.0)
_CONDITION: _Box = (400.0, 252.0, 500.0, 278.0)


def test_formula_and_condition_of_one_row_join(engine: Loader) -> None:
    raw = [
        _raw(engine, "text", _PARAGRAPH, 0),
        _raw(engine, "display_formula", _FORMULA, 1),
        _raw(engine, "display_formula", _CONDITION, 2),
    ]
    assert _page(engine, raw) == [
        ("Text", 0, list(_PARAGRAPH)),
        ("Equation", 1, [100.0, 250.0, 500.0, 280.0]),
    ]


def test_text_between_formulas_of_one_row_goes_with_them(engine: Loader) -> None:
    raw = [
        _raw(engine, "text", _PARAGRAPH, 0),
        _raw(engine, "display_formula", _FORMULA, 1),
        _raw(engine, "text", (320.0, 255.0, 380.0, 275.0), 2),
        _raw(engine, "display_formula", _CONDITION, 3),
    ]
    assert _page(engine, raw) == [
        ("Text", 0, list(_PARAGRAPH)),
        ("Equation", 1, [100.0, 250.0, 500.0, 280.0]),
    ]


def test_box_inside_an_equation_of_its_row_joins_it(engine: Loader) -> None:
    outer: _Box = (100.0, 300.0, 400.0, 340.0)
    raw = [
        _raw(engine, "display_formula", outer, 0),
        _raw(engine, "display_formula", (250.0, 305.0, 390.0, 335.0), 1),
    ]
    assert _page(engine, raw) == [("Equation", 0, list(outer))]


def test_formulas_of_one_row_in_two_columns_stay_apart(engine: Loader) -> None:
    raw = [
        _raw(engine, "text", (50.0, 100.0, 290.0, 200.0), 0),
        _raw(engine, "display_formula", (60.0, 250.0, 280.0, 280.0), 1),
        _raw(engine, "text", (50.0, 300.0, 290.0, 400.0), 2),
        _raw(engine, "text", (310.0, 100.0, 550.0, 200.0), 3),
        _raw(engine, "display_formula", (320.0, 250.0, 540.0, 280.0), 4),
        _raw(engine, "text", (310.0, 300.0, 550.0, 400.0), 5),
    ]
    assert [label for label, _, _ in _page(engine, raw)].count("Equation") == 2


_LINE: _Box = (100.0, 300.0, 400.0, 330.0)


@pytest.mark.parametrize(
    ("lines", "joined"),
    [
        # Touching lines.
        ([(120.0, 330.0, 380.0, 360.0)], [100.0, 300.0, 400.0, 360.0]),
        # Lines whose padded boxes overlap.
        ([(120.0, 326.0, 380.0, 356.0)], [100.0, 300.0, 400.0, 356.0]),
        # Three lines, the last one under STACK_GAP below the second.
        (
            [(120.0, 330.0, 380.0, 360.0), (120.0, 361.0, 420.0, 390.0)],
            [100.0, 300.0, 420.0, 390.0],
        ),
    ],
)
def test_lines_of_one_formula_join(
    engine: Loader, lines: list[_Box], joined: list[float]
) -> None:
    raw = [_raw(engine, "display_formula", _LINE, 0)] + [
        _raw(engine, "display_formula", line, order)
        for order, line in enumerate(lines, start=1)
    ]
    assert _page(engine, raw) == [("Equation", 0, joined)]


@pytest.mark.parametrize(
    "raw_boxes",
    [
        # Line spacing between two formulas of a list.
        [("display_formula", (120.0, 336.0, 380.0, 366.0))],
        # A formula of the next column.
        [("display_formula", (420.0, 330.0, 600.0, 360.0))],
        # A lower formula with its own label beside it.
        [
            ("display_formula", (120.0, 330.0, 380.0, 360.0)),
            ("text", (40.0, 332.0, 90.0, 358.0)),
        ],
        # Two numbered formulas.
        [
            ("formula_number", (480.0, 302.0, 520.0, 328.0)),
            ("display_formula", (120.0, 330.0, 380.0, 360.0)),
            ("formula_number", (480.0, 332.0, 520.0, 358.0)),
        ],
    ],
)
def test_stacked_formulas_stay_apart(
    engine: Loader, raw_boxes: list[tuple[str, _Box]]
) -> None:
    raw = [_raw(engine, "display_formula", _LINE, 0)] + [
        _raw(engine, v4_class, box, order)
        for order, (v4_class, box) in enumerate(raw_boxes, start=1)
    ]
    assert [label for label, _, _ in _page(engine, raw)].count("Equation") == 2


def test_formula_numbered_on_its_last_line_joins(engine: Loader) -> None:
    raw = [
        _raw(engine, "display_formula", _LINE, 0),
        _raw(engine, "display_formula", (120.0, 330.0, 380.0, 360.0), 1),
        _raw(engine, "formula_number", (480.0, 332.0, 520.0, 358.0), 2),
    ]
    assert _page(engine, raw) == [("Equation", 0, [100.0, 300.0, 520.0, 360.0])]


_BODY: _Box = (50.0, 100.0, 550.0, 400.0)


def test_text_splits_below_a_heading_inside(engine: Loader) -> None:
    heading: _Box = (50.0, 102.0, 400.0, 130.0)
    raw = [_raw(engine, "text", _BODY, 0), _raw(engine, "paragraph_title", heading, 1)]
    assert _page(engine, raw) == [
        ("SectionHeader", 0, list(heading)),
        ("Text", 1, [50.0, 130.0, 550.0, 400.0]),
    ]


def test_text_splits_around_an_equation_inside(engine: Loader) -> None:
    equation: _Box = (100.0, 200.0, 500.0, 260.0)
    raw = [_raw(engine, "text", _BODY, 0), _raw(engine, "display_formula", equation, 1)]
    assert [(label, bbox) for label, _, bbox in _page(engine, raw)] == [
        ("Text", [50.0, 100.0, 550.0, 200.0]),
        ("Equation", list(equation)),
        ("Text", [50.0, 260.0, 550.0, 400.0]),
    ]


def test_text_splits_once_around_overlapping_boxes_inside(engine: Loader) -> None:
    raw = [
        _raw(engine, "text", _BODY, 0),
        _raw(engine, "paragraph_title", (50.0, 200.0, 400.0, 240.0), 1),
        _raw(engine, "figure_title", (60.0, 230.0, 500.0, 250.0), 2),
        # The strip under the picture is padding, not a line.
        _raw(engine, "image", (50.0, 260.0, 550.0, 395.0), 3),
    ]
    texts = [bbox for label, _, bbox in _page(engine, raw) if label == "Text"]
    assert texts == [[50.0, 100.0, 550.0, 200.0], [50.0, 250.0, 550.0, 260.0]]


@pytest.mark.parametrize(
    ("v4_class", "box"),
    [
        # A box narrower than SPLIT_WIDTH of the text can have lines beside it.
        ("paragraph_title", (50.0, 200.0, 290.0, 230.0)),
        # A box over the whole text leaves no part with a line.
        ("paragraph_title", (50.0, 102.0, 550.0, 398.0)),
        # A text box inside another text box.
        ("text", (50.0, 200.0, 550.0, 230.0)),
        # A box that reaches out of the text.
        ("paragraph_title", (50.0, 380.0, 550.0, 460.0)),
    ],
)
def test_text_keeps_its_box(engine: Loader, v4_class: str, box: _Box) -> None:
    raw = [_raw(engine, "text", _BODY, 0), _raw(engine, v4_class, box, 1)]
    assert ("Text", 0, list(_BODY)) in _page(engine, raw)


@pytest.mark.parametrize(
    "items",
    [
        [(50.0, 102.0, 550.0, 398.0)],
        [(50.0, 100.0, 550.0, 250.0), (50.0, 250.0, 550.0, 400.0)],
    ],
)
def test_text_that_items_inside_cover_drops(engine: Loader, items: list[_Box]) -> None:
    raw = [_raw(engine, "text", _BODY, 0)]
    raw += [
        _raw(engine, "reference_content", box, n + 1) for n, box in enumerate(items)
    ]
    assert _page(engine, raw) == [
        ("ListItem", n + 1, list(box)) for n, box in enumerate(items)
    ]


def test_text_that_text_boxes_inside_cover_drops(engine: Loader) -> None:
    items: list[_Box] = [(52.0, 101.0, 548.0, 250.0), (52.0, 250.0, 548.0, 399.0)]
    raw = [_raw(engine, "text", _BODY, 0)]
    raw += [_raw(engine, "text", box, n + 1) for n, box in enumerate(items)]
    assert _page(engine, raw) == [
        ("Text", n + 1, list(box)) for n, box in enumerate(items)
    ]


def test_text_with_a_line_beside_its_items_stays(engine: Loader) -> None:
    # Text boxes inside leave a strip of 100 at the bottom, over half their
    # height, so the outer box can hold a line there.
    items: list[_Box] = [(50.0, 100.0, 550.0, 200.0), (50.0, 200.0, 550.0, 300.0)]
    raw = [_raw(engine, "text", _BODY, 0)]
    raw += [_raw(engine, "text", box, n + 1) for n, box in enumerate(items)]
    assert ("Text", 0, list(_BODY)) in _page(engine, raw)


def test_text_that_code_and_items_inside_cover_drops(engine: Loader) -> None:
    raw = [
        _raw(engine, "reference", _TEXT, 0),
        _raw(engine, "text", _ITEM_TOP, 1),
        _raw(engine, "text", _ITEM_BOTTOM, 2),
    ]
    donors = [
        _donor(engine, "code", _DONOR_ITEMS[0]),
        _donor(engine, "list_item", _DONOR_ITEMS[1]),
    ]
    assert _page(engine, raw, donors) == [
        ("Code", 1, list(_DONOR_ITEMS[0])),
        ("ListItem", 2, list(_DONOR_ITEMS[1])),
    ]


def test_text_that_a_larger_list_item_covers_drops(engine: Loader) -> None:
    text: _Box = (60.0, 100.0, 540.0, 140.0)
    item: _Box = (58.0, 98.0, 542.0, 142.0)
    raw = [_raw(engine, "text", text, 0), _raw(engine, "reference_content", item, 1)]
    assert _page(engine, raw) == [("ListItem", 1, list(item))]


@pytest.mark.parametrize(
    "items",
    [
        # A box over half the width leaves prose beside it.
        [(50.0, 100.0, 300.0, 400.0)],
        # A tall box makes a gap of a line look like padding.
        [(50.0, 100.0, 550.0, 320.0)],
    ],
)
def test_text_with_room_beside_its_items_stays(
    engine: Loader, items: list[_Box]
) -> None:
    raw = [_raw(engine, "text", _BODY, 0)]
    raw += [_raw(engine, "text", box, n + 1) for n, box in enumerate(items)]
    assert ("Text", 0, list(_BODY)) in _page(engine, raw)


_PICTURE: _Box = (100.0, 100.0, 500.0, 500.0)


@pytest.mark.parametrize("picture_class", ["image", "chart"])
def test_picture_gives_up_bottom_strip_to_caption(
    engine: Loader, picture_class: str
) -> None:
    caption: _Box = (200.0, 460.0, 400.0, 490.0)
    raw = [
        _raw(engine, picture_class, _PICTURE, 0),
        _raw(engine, "figure_title", caption, 1),
    ]
    boxes = engine("surya.layout.v4").page_boxes(raw, [])
    assert [(box.label, box.bbox) for box in boxes][1] == ("Caption", list(caption))
    assert boxes[0].bbox == [100.0, 100.0, 500.0, 460.0]
    assert boxes[0].polygon == [
        [100.0, 100.0],
        [500.0, 100.0],
        [500.0, 460.0],
        [100.0, 460.0],
    ]


@pytest.mark.parametrize(
    ("text", "picture"),
    [
        # Reaches into the top side from above the picture.
        ((80.0, 60.0, 520.0, 130.0), [100.0, 130.0, 500.0, 500.0]),
        # Reaches into the left side from beside the picture.
        ((20.0, 150.0, 160.0, 450.0), [160.0, 100.0, 500.0, 500.0]),
        # Lies at the right side of the picture.
        ((420.0, 300.0, 500.0, 330.0), [100.0, 100.0, 420.0, 500.0]),
    ],
)
def test_picture_gives_up_the_side_a_text_box_reaches_least(
    engine: Loader, text: _Box, picture: list[float]
) -> None:
    raw = [_raw(engine, "image", _PICTURE, 0), _raw(engine, "text", text, 1)]
    assert _page(engine, raw) == [("Picture", 0, picture), ("Text", 1, list(text))]


def test_picture_gives_up_strips_on_opposite_sides(engine: Loader) -> None:
    top: _Box = (150.0, 100.0, 300.0, 140.0)
    bottom: _Box = (150.0, 470.0, 300.0, 500.0)
    raw = [
        _raw(engine, "image", _PICTURE, 0),
        _raw(engine, "paragraph_title", top, 1),
        _raw(engine, "figure_title", bottom, 2),
    ]
    assert _page(engine, raw)[0] == ("Picture", 0, [100.0, 140.0, 500.0, 470.0])


@pytest.mark.parametrize(
    ("v4_class", "box"),
    [
        # A label in the middle of the drawing.
        ("text", (250.0, 250.0, 300.0, 270.0)),
        # A text box over the whole picture.
        ("text", (90.0, 90.0, 510.0, 510.0)),
        # A box beside the picture that only touches it.
        ("text", (500.0, 150.0, 600.0, 200.0)),
        # A box on the side whose lines the body does not render.
        ("header", (150.0, 100.0, 300.0, 130.0)),
        ("display_formula", (150.0, 460.0, 300.0, 490.0)),
    ],
)
def test_picture_keeps_box_it_does_not_cut_off(
    engine: Loader, v4_class: str, box: _Box
) -> None:
    raw = [_raw(engine, "image", _PICTURE, 0), _raw(engine, v4_class, box, 1)]
    assert _page(engine, raw)[0] == ("Picture", 0, list(_PICTURE))


def _labels(engine: Loader, raw: list[Any]) -> list[tuple[int, list[float]]]:
    return [(position, bbox) for _, position, bbox in _page(engine, raw)]


def test_lower_box_of_a_column_goes_after_the_upper(engine: Loader) -> None:
    upper: _Box = (50.0, 100.0, 550.0, 150.0)
    lower: _Box = (50.0, 300.0, 550.0, 350.0)
    raw = [
        _raw(engine, "text", lower, 0),
        _raw(engine, "paragraph_title", upper, 1),
    ]
    assert _page(engine, raw) == [
        ("SectionHeader", 0, list(upper)),
        ("Text", 1, list(lower)),
    ]


def test_columns_keep_the_order_of_the_model(engine: Loader) -> None:
    left_top: _Box = (50.0, 100.0, 290.0, 200.0)
    left_bottom: _Box = (50.0, 220.0, 290.0, 300.0)
    right_top: _Box = (310.0, 100.0, 550.0, 200.0)
    right_bottom: _Box = (310.0, 220.0, 550.0, 300.0)
    raw = [
        _raw(engine, "text", left_top, 0),
        _raw(engine, "text", left_bottom, 1),
        _raw(engine, "text", right_bottom, 2),
        _raw(engine, "text", right_top, 3),
    ]
    assert _labels(engine, raw) == [
        (0, list(left_top)),
        (1, list(left_bottom)),
        (2, list(right_top)),
        (3, list(right_bottom)),
    ]


def test_interleaved_columns_keep_the_slots_of_each_column(engine: Loader) -> None:
    left_top: _Box = (50.0, 100.0, 290.0, 200.0)
    left_bottom: _Box = (50.0, 220.0, 290.0, 300.0)
    right_top: _Box = (310.0, 100.0, 550.0, 200.0)
    right_bottom: _Box = (310.0, 220.0, 550.0, 300.0)
    raw = [
        _raw(engine, "text", left_bottom, 0),
        _raw(engine, "text", right_top, 1),
        _raw(engine, "text", left_top, 2),
        _raw(engine, "text", right_bottom, 3),
    ]
    assert _labels(engine, raw) == [
        (0, list(left_top)),
        (1, list(right_top)),
        (2, list(left_bottom)),
        (3, list(right_bottom)),
    ]


@pytest.mark.parametrize(
    "boxes",
    [
        # A caption over two columns, read after the top of the left one.
        [
            (50.0, 100.0, 290.0, 200.0),
            (50.0, 220.0, 550.0, 240.0),
            (50.0, 260.0, 290.0, 400.0),
            (310.0, 100.0, 550.0, 200.0),
            (310.0, 260.0, 550.0, 400.0),
        ],
        # A number in the gutter under an equation of the right column that
        # reaches into the left one.
        [
            (50.0, 100.0, 300.0, 280.0),
            (272.0, 290.0, 298.0, 302.0),
            (50.0, 310.0, 300.0, 400.0),
            (270.0, 100.0, 550.0, 130.0),
            (310.0, 140.0, 550.0, 400.0),
        ],
        # A box inside another box shares its rows.
        [(50.0, 100.0, 550.0, 300.0), (60.0, 110.0, 300.0, 130.0)],
    ],
)
def test_box_of_two_columns_keeps_its_place(engine: Loader, boxes: list[_Box]) -> None:
    raw = [_raw(engine, "text", box, order) for order, box in enumerate(boxes)]
    assert _labels(engine, raw) == [
        (order, list(box)) for order, box in enumerate(boxes)
    ]


def test_other_boxes_keep_their_place_in_the_order(engine: Loader) -> None:
    upper: _Box = (50.0, 100.0, 550.0, 150.0)
    lower: _Box = (50.0, 300.0, 550.0, 350.0)
    raw = [
        _raw(engine, "text", lower, 0),
        _raw(engine, "image", (50.0, 400.0, 550.0, 600.0), 1),
        _raw(engine, "display_formula", upper, 2),
    ]
    assert _page(engine, raw) == [
        ("Equation", 0, list(upper)),
        ("Picture", 1, [50.0, 400.0, 550.0, 600.0]),
        ("Text", 2, list(lower)),
    ]


@dataclass
class _Pixels:
    images: list[Image.Image]
    moved_to: tuple[Any, ...] = ()

    def to(self, *args: Any) -> _Pixels:
        self.moved_to = args
        return self


@dataclass
class _Processor:
    """Returns the boxes of each page by its width, as post-processing lists."""

    pages: dict[int, dict[str, list[Any]]]
    calls: list[list[tuple[int, int]]] = field(default_factory=list)

    def __call__(self, images: list[Image.Image], return_tensors: str) -> Any:
        assert return_tensors == "pt"
        assert all(image.mode == "RGB" for image in images)
        return {"pixel_values": _Pixels(images)}

    def post_process_object_detection(
        self, outputs: _Pixels, threshold: float, target_sizes: list[tuple[int, int]]
    ) -> list[dict[str, list[Any]]]:
        assert threshold == 0.3
        self.calls.append(target_sizes)
        return [self.pages[image.width] for image in outputs.images]


@dataclass
class _Model:
    id2label: dict[int, str]
    seen: list[_Pixels] = field(default_factory=list)

    @property
    def config(self) -> Any:
        return types.SimpleNamespace(id2label=self.id2label)

    def __call__(self, pixel_values: _Pixels) -> _Pixels:
        self.seen.append(pixel_values)
        return pixel_values


_V4_LABELS = {0: "text", 1: "paragraph_title", 2: "formula_number"}
_DONOR_LABELS = {0: "text", 1: "list_item"}


def _result(*boxes: tuple[int, float, _Box, int]) -> dict[str, list[Any]]:
    return {
        "labels": [label for label, _, _, _ in boxes],
        "scores": [score for _, score, _, _ in boxes],
        "boxes": [list(box) for _, _, box, _ in boxes],
        "polygon_points": [
            [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]
            for _, _, (x0, y0, x1, y1), _ in boxes
        ],
        "order_seq": [order for _, _, _, order in boxes],
    }


def _donor_result(*boxes: tuple[int, float, _Box]) -> dict[str, list[Any]]:
    return {
        "labels": [label for label, _, _ in boxes],
        "scores": [score for _, score, _ in boxes],
        "boxes": [list(box) for _, _, box in boxes],
    }


def _predictor(
    engine: Loader,
    layout: _Processor,
    donor: _Processor,
    device: str = "cpu",
) -> Any:
    v4 = engine("surya.layout.v4")
    predictor = v4.V4LayoutPredictor(
        v4.Detector(_Model(_V4_LABELS), layout),
        v4.Detector(_Model(_DONOR_LABELS), donor),
        device,
        "float32",
    )
    predictor.disable_tqdm = True
    return predictor


@pytest.fixture
def fake_torch(engine: Loader) -> Iterator[None]:
    # Not monkeypatch: an autouse fixture sets it up before `engine`, so its
    # undo would run after `engine` restores the real torch and remove it.
    torch = types.ModuleType("torch")
    torch.inference_mode = contextlib.nullcontext  # type: ignore[attr-defined]
    sys.modules["torch"] = torch
    try:
        yield
    finally:
        del sys.modules["torch"]


def test_predictor_returns_one_layout_result_per_page(
    engine: Loader, fake_torch: None
) -> None:
    layout = _Processor(
        {
            600: _result((1, 0.8, _TEXT, 0), (0, 0.9, _TABLE, 1)),
            500: _result((2, 0.9, _NUMBER, 0)),
        }
    )
    donor = _Processor({600: _donor_result(), 500: _donor_result()})
    predictor = _predictor(engine, layout, donor)
    images = [Image.new("L", (600, 800), "white"), Image.new("RGB", (500, 700))]

    results = predictor(images, batch_size=1)

    assert layout.calls == [[(800, 600)], [(700, 500)]]
    assert donor.calls == layout.calls
    assert [result.image_bbox for result in results] == [
        [0, 0, 600, 800],
        [0, 0, 500, 700],
    ]
    first = results[0].bboxes
    assert [(box.label, box.position, box.bbox) for box in first] == [
        ("SectionHeader", 0, list(_TEXT)),
        ("Text", 1, list(_TABLE)),
    ]
    assert first[0].polygon == [
        [50.0, 100.0],
        [550.0, 100.0],
        [550.0, 200.0],
        [50.0, 200.0],
    ]
    assert first[0].top_k == {"SectionHeader": 0.8}
    assert first[0].confidence == 0.8
    assert [(box.label, box.bbox) for box in results[1].bboxes] == [
        ("Text", list(_NUMBER))
    ]


def test_predictor_splits_text_by_donor_items(engine: Loader, fake_torch: None) -> None:
    layout = _Processor({600: _result((0, 0.9, _TEXT, 0))})
    donor = _Processor(
        {
            600: _donor_result(
                (1, 0.75, _ITEM_BOTTOM), (0, 0.9, _TEXT), (1, 0.8, _ITEM_TOP)
            )
        }
    )
    predictor = _predictor(engine, layout, donor)

    (result,) = predictor([Image.new("RGB", (600, 800))])

    assert [(box.label, box.position, box.bbox) for box in result.bboxes] == [
        ("ListItem", 0, list(_ITEM_TOP)),
        ("ListItem", 0, list(_ITEM_BOTTOM)),
    ]


def test_predictor_moves_pixels_to_its_device(engine: Loader, fake_torch: None) -> None:
    predictor = _predictor(
        engine, _Processor({600: _result()}), _Processor({600: _donor_result()}), "cuda"
    )

    results = predictor([Image.new("RGB", (600, 800))])

    for detector in (predictor.layout, predictor.donor):
        assert [pixels.moved_to for pixels in detector.model.seen] == [
            ("cuda", "float32")
        ]
    assert [result.bboxes for result in results] == [[]]


def test_predictor_without_images_returns_nothing(engine: Loader) -> None:
    predictor = _predictor(engine, _Processor({}), _Processor({}))
    assert predictor([]) == []
