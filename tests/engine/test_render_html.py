"""The Markdown output keeps the HTML that the renderer converted."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from PIL import Image

from ._helpers import Loader


def test_output_holds_converted_html(
    engine: Loader, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = engine("marker.renderers.markdown")
    html = "<h2>Title</h2><p>Body text</p>"
    document = SimpleNamespace(render=lambda config: object())
    monkeypatch.setattr(
        module.MarkdownRenderer, "extract_html", lambda *args: (html, {})
    )
    monkeypatch.setattr(
        module.MarkdownRenderer, "generate_document_metadata", lambda *args: {}
    )

    output = module.MarkdownRenderer()(document)

    assert output.html == html
    assert output.markdown == "## Title\n\nBody text"


def test_picture_files_are_named_by_type(engine: Loader) -> None:
    page_class = engine("marker.schema.groups.page").PageGroup
    blocks = engine("marker.schema.blocks")
    box = engine("marker.schema.polygon").PolygonBox.from_bbox
    page = page_class(polygon=box([0, 0, 600, 800]), page_id=0, structure=[])
    page.lowres_image = page.highres_image = Image.new("RGB", (600, 800), "white")
    for number, block_class in enumerate((blocks.Figure, blocks.Picture)):
        top = 100 + 300 * number
        block = block_class(polygon=box([100, top, 500, top + 200]), page_id=0)
        page.add_structure(page.add_full_block(block))
    document = engine("marker.schema.document").Document(
        filepath="invented.pdf", pages=[page]
    )

    output = engine("marker.renderers.markdown").MarkdownRenderer()(document)

    names = ["_page_0_Chart_0.jpeg", "_page_0_Picture_1.jpeg"]
    assert sorted(output.images) == names
    assert all(f"![]({name})" in output.markdown for name in names)
