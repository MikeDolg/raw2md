"""A row that a spanning cell covers entirely keeps its empty `<tr>`."""

from __future__ import annotations

from types import SimpleNamespace

from ._helpers import Loader


def _cell(row_id: int, col_id: int, text: str, rowspan: int = 1) -> SimpleNamespace:
    def assemble_html(*_args: object, **_kwargs: object) -> str:
        return f"<td>{text}</td>"

    return SimpleNamespace(
        row_id=row_id,
        col_id=col_id,
        rowspan=rowspan,
        assemble_html=assemble_html,
    )


def test_a_fully_covered_row_keeps_its_tr(engine: Loader) -> None:
    table = engine("marker.schema.blocks.basetable").BaseTable
    cells = [_cell(0, 0, "title", rowspan=2), _cell(2, 0, "a"), _cell(2, 1, "b")]
    html = table.format_cells(None, [], None, child_cells=cells)
    assert html.count("<tr>") == 3
    assert "<tr></tr>" in html


def test_a_row_without_a_span_gap_adds_no_tr(engine: Loader) -> None:
    table = engine("marker.schema.blocks.basetable").BaseTable
    cells = [_cell(0, 0, "a"), _cell(1, 0, "b")]
    html = table.format_cells(None, [], None, child_cells=cells)
    assert html.count("<tr>") == 2
