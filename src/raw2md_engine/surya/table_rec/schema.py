from pydantic import BaseModel

from raw2md_engine.surya.common.polygon import PolygonBox


class TableCell(PolygonBox):
    row_id: int
    colspan: int
    within_row_id: int
    cell_id: int
    is_header: bool
    rowspan: int | None = None
    merge_up: bool = False
    merge_down: bool = False
    col_id: int | None = None
    text_lines: list[dict] | None = None

    @property
    def label(self):
        return f"Cell {self.cell_id} {self.rowspan}/{self.colspan}"


class TableRow(PolygonBox):
    row_id: int
    is_header: bool

    @property
    def label(self):
        return f"Row {self.row_id}"


class TableCol(PolygonBox):
    col_id: int
    is_header: bool

    @property
    def label(self):
        return f"Column {self.col_id}"


class TableDetection(BaseModel):
    """A box of the structure model in crop pixels, with its label and score."""

    label: str
    score: float
    bbox: list[float]


class TableResult(BaseModel):
    cells: list[TableCell]
    unmerged_cells: list[TableCell]
    rows: list[TableRow]
    cols: list[TableCol]
    image_bbox: list[float]
    # The boxes of the structure model that the grid comes from.
    detections: list[TableDetection] = []
