"""A footnote goes to the foot of its page only from the foot of its column.

A note that stands above other content of its column stays in place. Another
note, a hidden block, and a text block without a letter do not count.
"""

from __future__ import annotations

from typing import Any

import pytest

from ._helpers import Loader

_PAGE = (0.0, 0.0, 600.0, 800.0)
Box = tuple[float, float, float, float]


class _Page:
    """Builds one invented page, block by block in reading order."""

    def __init__(self, engine: Loader, page_id: int = 0) -> None:
        self.engine = engine
        page_class = engine("marker.schema.groups.page").PageGroup
        self.page = page_class(polygon=self.box(_PAGE), page_id=page_id, structure=[])
        self.names: dict[Any, str] = {}

    def box(self, box: Box) -> Any:
        return self.engine("marker.schema.polygon").PolygonBox.from_bbox(list(box))

    def child(self, path: str, class_name: str, box: Box, **fields: Any) -> Any:
        block_class = getattr(self.engine(path), class_name)
        return self.page.add_full_block(
            block_class(polygon=self.box(box), page_id=self.page.page_id, **fields)
        )

    def add(self, name: str, kind: str, box: Box, text: str = "") -> Any:
        block_type = self.engine("marker.schema").BlockTypes[kind]
        block_class = self.engine("marker.schema.registry").get_block_class(block_type)
        block = self.page.add_full_block(
            block_class(
                polygon=self.box(box),
                page_id=self.page.page_id,
                block_type=block_type,
            )
        )
        self.page.add_structure(block)
        self.names[block.id] = name
        if text:
            line = self.child("marker.schema.text.line", "Line", box)
            span = self.child(
                "marker.schema.text.span",
                "Span",
                box,
                text=text + "\n",
                formats=["plain"],
                font="Unknown",
                font_weight=0,
                font_size=0,
                minimum_position=0,
                maximum_position=0,
            )
            line.add_structure(span)
            block.add_structure(line)
        return block

    def order(self) -> list[str]:
        """The names of the blocks after the footnote processor."""
        document = self.engine("marker.schema.document").Document(
            filepath="invented.pdf", pages=[self.page]
        )
        self.engine("marker.processors.footnote").FootnoteProcessor()(document)
        return [self.names[block_id] for block_id in self.page.structure]


def test_note_above_a_table_stays(engine: Loader) -> None:
    page = _Page(engine)
    page.add("intro", "Text", (50, 50, 550, 90), "The sizes follow.")
    page.add("note", "Footnote", (50, 100, 550, 120), "Bold sizes are preferred.")
    page.add("table", "Table", (50, 140, 550, 400))

    assert page.order() == ["intro", "note", "table"]


def test_note_above_a_paragraph_stays(engine: Loader) -> None:
    page = _Page(engine)
    page.add("note", "Footnote", (50, 100, 300, 120), "Figure 2 shows both models.")
    page.add("text", "Text", (50, 140, 550, 200), "The first model has one valve.")

    assert page.order() == ["note", "text"]


def test_note_at_the_foot_of_one_column_goes_to_the_end(engine: Loader) -> None:
    page = _Page(engine)
    page.add("first", "Text", (50, 50, 550, 300), "The valve opens.")
    page.add("note", "Footnote", (50, 740, 550, 760), "1 At rest.")
    page.add("second", "Text", (50, 320, 550, 700), "The pump stops.")

    assert page.order() == ["first", "second", "note"]


def test_note_at_the_foot_of_the_left_column_goes_to_the_end(
    engine: Loader,
) -> None:
    page = _Page(engine)
    page.add("left", "Text", (50, 50, 290, 690), "The valve opens when the")
    page.add("note", "Footnote", (50, 700, 290, 760), "1 At rest.")
    page.add("right", "Text", (310, 50, 550, 760), "pressure rises.")

    assert page.order() == ["left", "right", "note"]


def test_several_notes_at_the_foot_keep_their_order(engine: Loader) -> None:
    page = _Page(engine)
    page.add("first", "Footnote", (50, 700, 550, 720), "1 At rest.")
    page.add("second", "Footnote", (50, 730, 550, 750), "2 Under load.")
    page.add("text", "Text", (50, 50, 550, 600), "The valve opens.")

    assert page.order() == ["text", "first", "second"]


def test_full_width_block_under_a_note_keeps_it(engine: Loader) -> None:
    page = _Page(engine)
    page.add("note", "Footnote", (50, 300, 290, 320), "1 At rest.")
    page.add("right", "Text", (310, 50, 550, 320), "The pump stops.")
    page.add("wide", "Table", (50, 400, 550, 700))

    assert page.order() == ["note", "right", "wide"]


def test_blocks_that_overlap_the_foot_of_a_note_keep_it(engine: Loader) -> None:
    page = _Page(engine)
    page.add("note", "Footnote", (50, 100, 550, 123), "Sizes in bold.")
    page.add("table", "Table", (50, 120, 550, 400))

    assert page.order() == ["note", "table"]


def test_hidden_block_and_footer_under_a_note_do_not_count(engine: Loader) -> None:
    page = _Page(engine)
    page.add("note", "Footnote", (50, 700, 550, 720), "1 At rest.")
    running = page.add("running", "Text", (50, 730, 550, 750), "Invented Manual")
    running.ignore_for_output = True
    page.add("footer", "PageFooter", (50, 760, 550, 790), "Page seven")

    assert page.order() == ["running", "footer", "note"]


def test_page_number_read_as_text_does_not_count(engine: Loader) -> None:
    page = _Page(engine)
    page.add("note", "Footnote", (50, 700, 550, 720), "1 At rest.")
    page.add("number", "Text", (280, 760, 320, 780), "17")

    assert page.order() == ["number", "note"]


@pytest.mark.parametrize("hidden", [True, False], ids=["hidden-logo", "logo"])
def test_group_under_a_note_counts_only_with_content(
    engine: Loader, hidden: bool
) -> None:
    page = _Page(engine)
    page.add("left", "Text", (50, 50, 290, 600), "The valve opens.")
    page.add("note", "Footnote", (50, 620, 290, 640), "1 At rest.")
    page.add("right", "Text", (310, 50, 550, 600), "The pump stops.")
    group = page.add("group", "PictureGroup", (50, 660, 290, 780))
    logo = page.add("logo", "Picture", (50, 660, 290, 720))
    logo.ignore_for_output = hidden
    mark = page.add("mark", "Footnote", (50, 730, 290, 780), "2 Under load.")
    for member in (logo, mark):
        page.page.structure.remove(member.id)
    group.structure = [logo.id, mark.id]
    moved = ["left", "right", "note", "group"]

    assert page.order() == (moved if hidden else ["left", "note", "right", "group"])


def test_block_that_moved_from_the_next_page_does_not_count(engine: Loader) -> None:
    page = _Page(engine)
    page.add("note", "Footnote", (50, 700, 550, 720), "1 At rest.")
    other = _Page(engine, page_id=1)
    for name in ("first", "second", "third", "moved"):
        moved = other.add(name, "Text", (50, 730, 550, 750), "The pump stops.")
    page.page.add_structure(moved)
    page.names[moved.id] = "moved"
    document = engine("marker.schema.document").Document(
        filepath="invented.pdf", pages=[page.page, other.page]
    )

    engine("marker.processors.footnote").FootnoteProcessor()(document)

    assert [page.names[i] for i in page.page.structure] == ["moved", "note"]


def test_group_of_notes_at_the_foot_keeps_the_order_of_notes(engine: Loader) -> None:
    page = _Page(engine)
    page.add("first", "Footnote", (50, 620, 550, 640), "1 At rest.")
    group = page.add("group", "PictureGroup", (50, 660, 550, 780))
    logo = page.add("logo", "Picture", (50, 660, 550, 720))
    logo.ignore_for_output = True
    mark = page.add("mark", "Footnote", (50, 730, 550, 780), "2 Under load.")
    for member in (logo, mark):
        page.page.structure.remove(member.id)
    group.structure = [logo.id, mark.id]
    page.add("text", "Text", (50, 50, 550, 600), "The valve opens.")

    assert page.order() == ["text", "first", "group"]
