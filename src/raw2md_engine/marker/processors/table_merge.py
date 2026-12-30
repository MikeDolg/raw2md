import math
import re
from collections.abc import Iterable
from statistics import median
from typing import Annotated

from raw2md.mdtext.tables import is_number_value
from raw2md_engine.marker.processors import BaseProcessor
from raw2md_engine.marker.schema import BlockTypes
from raw2md_engine.marker.schema.blocks import Block, BlockId
from raw2md_engine.marker.schema.blocks.tablecell import TableCell
from raw2md_engine.marker.schema.document import Document
from raw2md_engine.marker.schema.groups.page import PageGroup
from raw2md_engine.marker.schema.polygon import PolygonBox

GROUP_TYPES = (
    BlockTypes.FigureGroup,
    BlockTypes.TableGroup,
    BlockTypes.ListGroup,
    BlockTypes.PictureGroup,
)
FURNITURE_TYPES = (BlockTypes.PageHeader, BlockTypes.PageFooter)

Span = tuple[float, float]
Row = list[TableCell]

# The fewest values of a column that holds numbers among other values.
MAJORITY_MIN_VALUES = 3

# An order number or a type code: `4XA 100-2`, `DIN 974`.
CODE_RE = re.compile(r"(?=.*\d)\S{2,}(?: [^\s\d]*\d\S*)*")
# A formula, an inline tag and a soft hyphen are no words and split none.
MARKUP_RE = re.compile(r"<math.*?</math>|</?[a-z]+>|\u00ad")
IDEOGRAPH_RE = re.compile(r"[\u3400-\u9fff]")
WORD_RE = re.compile(r"[^\W\d_\u3400-\u9fff]+")


class TableMergeProcessor(BaseProcessor):
    """
    Joins a table that a page break or a column break cuts in two. The table
    that closes a page takes the rows of the table that opens the next page,
    and the table that ends a column takes the rows of the table that opens
    the next column of the page, when only running headers, footers and
    hidden blocks stand between them, at a page break also the footnotes that
    close the page, and:
    - the column counts are equal, or differ by one and each column of the
      narrower part overlaps one column of the wider part along x;
    - the first rows of the second part repeat the first rows of the first
      part cell for cell, or the table model reads its first row as data.
    Only header rows repeat past the first row, and the join stops when a
    cell spans over the cut. The repeated rows go. A second part that opens with a header of its own
    stays a table of its own, and so does a table whose first row repeats a
    run of its own cells: records set side by side. The cells keep their page; a table that runs
    over three pages or columns or more joins as a chain.
    At a column break, each column of one part also overlaps the column of
    the other part that it joins, both measured as a share of the width of
    their own table: two tables side by side with other column widths stay
    apart.
    A first row of the second part that the table model flags as a header
    reads as data when each of its filled cells has the form of its column
    in the data rows of the first part, and one of those columns at least
    holds numbers or one code in every row: a row of words over columns of
    numbers stays a header. A placeholder `-`, `/`, `*` or `_` counts as a
    number, a column of three values or more holds numbers when most of its
    values are numbers, and a cell over several columns takes any form. A
    row that fills only the first column, a label, reads as data when the
    first later row that fills another column reads as data.
    At a page break, a flagged first row of words also reads as data when the
    column counts are equal, each column edge keeps its place on the page, no
    cell repeats a header cell of the first part, no words stand over a column
    of numbers or codes or in a column of numbers of the first part, and one
    cell is a phrase in a column of phrases.
    """

    block_types = (BlockTypes.Table,)
    column_gap_ratio: Annotated[
        float,
        "The share of the table width that the gap before the next column must pass.",
    ] = 0.02
    number_share: Annotated[
        float,
        "The share of numbers in a column of three values or more that holds numbers.",
    ] = 0.8
    edge_tolerance: Annotated[
        float,
        "The share of the page width that a column edge may move over a page break.",
    ] = 0.02
    phrase_words: Annotated[
        int,
        "The fewest words of a phrase; two ideographs count as one word.",
    ] = 5

    def __init__(self, config=None):
        super().__init__(config)
        self.frames: dict[BlockId, Span] = {}

    def __call__(self, document: Document):
        pages = document.pages
        # The edges come before any join: a part that joins still closes its page.
        edges = [self.content_blocks(document, page) for page in pages]
        # A joined cell keeps the x span of the table that it came from.
        self.frames = {
            cell.id: (block.polygon.x_start, block.polygon.x_end)
            for blocks in edges
            for block, _ in blocks
            if block.block_type in self.block_types
            for cell in block.contained_blocks(document, (BlockTypes.TableCell,))
        }
        heads: dict[BlockId, Block] = {}
        for index, page in enumerate(pages):
            for (last, _), (first, parent) in zip(
                edges[index], edges[index][1:], strict=False
            ):
                if self.opens_next_column(last, first):
                    self.merge(document, heads, last, first, parent, column_cut=True)
            if index + 1 == len(pages) or pages[index + 1].page_id != page.page_id + 1:
                continue
            last = self.last_above_footnotes(edges[index])
            if last is None or not edges[index + 1]:
                continue
            first, parent = edges[index + 1][0]
            self.merge(document, heads, last, first, parent, column_cut=False)

    @staticmethod
    def last_above_footnotes(blocks: list[tuple[Block, Block]]) -> Block | None:
        """The last block of a page, past the footnotes that close it."""
        return next(
            (
                block
                for block, _ in reversed(blocks)
                if block.block_type != BlockTypes.Footnote
            ),
            None,
        )

    def opens_next_column(self, block: Block, next_block: Block) -> bool:
        gap = block.polygon.width * self.column_gap_ratio
        return math.floor(next_block.polygon.y_start) <= math.ceil(
            block.polygon.y_start
        ) and next_block.polygon.x_start > (block.polygon.x_end + gap)

    def merge(
        self,
        document: Document,
        heads: dict[BlockId, Block],
        last: Block,
        first: Block,
        parent: Block,
        column_cut: bool,
    ) -> None:
        if last.block_type not in self.block_types:
            return
        if first.block_type not in self.block_types:
            return
        head = heads.get(last.id, last)
        if self.join(document, head, first, column_cut):
            parent.remove_structure_items([first.id])
            heads[first.id] = head

    @staticmethod
    def is_content(block: Block) -> bool:
        return not (
            block.removed
            or block.ignore_for_output
            or block.block_type in FURNITURE_TYPES
        )

    def content_blocks(
        self, document: Document, page: PageGroup
    ) -> list[tuple[Block, Block]]:
        """The content blocks of the page in order, each with its parent."""
        blocks: list[tuple[Block, Block]] = []
        for block in page.structure_blocks(page):
            if not self.is_content(block):
                continue
            if block.block_type in GROUP_TYPES:
                blocks += [
                    (child, block)
                    for child in block.structure_blocks(document)
                    if self.is_content(child)
                ]
            else:
                blocks.append((block, page))
        return blocks

    def join(
        self, document: Document, head: Block, part: Block, column_cut: bool
    ) -> bool:
        """Move the rows of `part` into `head`; False leaves both as they are.

        At a column break the columns compare as shares of their table width.
        """
        if head.html or part.html:
            return False
        head_cells = head.contained_blocks(document, (BlockTypes.TableCell,))
        part_cells = part.contained_blocks(document, (BlockTypes.TableCell,))
        if not head_cells or not part_cells:
            return False

        frames = self.frames if column_cut else None
        maps = self.column_maps(head_cells, part_cells, frames)
        if maps is None:
            return False
        head_map, part_map = maps
        head_width = self.column_count(head_cells)
        part_width = self.column_count(part_cells)

        head_rows = [row for row in self.rows(head_cells) if self.has_text(row)]
        part_rows = [row for row in self.rows(part_cells) if self.has_text(row)]
        if not part_rows:
            return False
        # A table that sets its records several columns up reads down each
        # column of a page; a join would put the next page between them.
        if self.repeats_columns(part_rows[0]) or (
            head_rows and self.repeats_columns(head_rows[0])
        ):
            return False
        repeated = 0
        for index, (head_row, part_row) in enumerate(
            zip(head_rows, part_rows, strict=False)
        ):
            if self.row_key(head_row, head_map) != self.row_key(part_row, part_map):
                break
            # Past the first row only a header row repeats; equal data rows
            # are records.
            if index and not any(cell.header_row for cell in (*head_row, *part_row)):
                break
            repeated += 1
        if repeated == len(part_rows):
            return False
        first_row = part_rows[repeated]
        flagged = any(cell.header_row for cell in first_row)
        head_data = [
            row for row in head_rows if not any(cell.header_row for cell in row)
        ]
        as_data = (
            self.data_rows(part_rows, part_map, head_data, head_map)
            if flagged and not repeated
            else 0
        )
        if (
            flagged
            and not (repeated or as_data or column_cut)
            and head_width == part_width
            and self.edges_agree(document, head_cells, part_cells, head_width)
            and self.continues_phrases(head_rows, head_data, part_rows)
        ):
            as_data = 1
        # A header row that did not repeat belongs to a table of its own.
        # A cell that spans over the cut cannot move with the rows after it.
        first_kept = first_row[0].row_id
        if (flagged and not as_data) or any(
            cell.row_id < first_kept < cell.row_id + cell.rowspan for cell in part_cells
        ):
            return False
        for row in part_rows[:as_data]:
            for cell in row:
                cell.header_row = cell.is_header = False
        kept = [cell for cell in part_cells if cell.row_id >= first_kept]
        offset = max(cell.row_id + cell.rowspan for cell in head_cells) - first_kept
        for cell in kept:
            cell.row_id += offset

        narrow = None
        if head_width < part_width:
            narrow, column_map, wide = head_cells, head_map, part_cells
        elif part_width < head_width:
            narrow, column_map, wide = kept, part_map, head_cells
        if narrow is not None:
            self.remap_columns(narrow, column_map)

        for cell in kept:
            head.add_structure(cell)
        part.structure = []

        if narrow is not None:
            width = max(head_width, part_width)
            spans = self.column_spans(wide, width, frames)
            missing = next(col for col in range(width) if col not in column_map)
            for filler, frame in self.fillers(narrow, missing, spans[missing], frames):
                document.get_page(filler.page_id).add_full_block(filler)
                head.add_structure(filler)
                self.frames[filler.id] = frame
        return True

    @staticmethod
    def column_count(cells: list[TableCell]) -> int:
        return max(cell.col_id + cell.colspan for cell in cells)

    def column_maps(
        self,
        head: list[TableCell],
        part: list[TableCell],
        frames: dict[BlockId, Span] | None,
    ) -> tuple[list[int], list[int]] | None:
        """The column of the joined table for each column of each part.

        None when the columns of the parts do not agree.
        """
        head_width = self.column_count(head)
        part_width = self.column_count(part)
        head_map = list(range(head_width))
        part_map = list(range(part_width))
        if head_width == part_width:
            if frames is not None and not self.columns_align(
                head, part, head_width, frames
            ):
                return None
            return head_map, part_map
        if abs(head_width - part_width) != 1:
            return None
        if head_width < part_width:
            found = self.column_map(head, part, head_width, part_width, frames)
            return None if found is None else (found, part_map)
        found = self.column_map(part, head, part_width, head_width, frames)
        return None if found is None else (head_map, found)

    @staticmethod
    def column_spans(
        cells: list[TableCell], width: int, frames: dict[BlockId, Span] | None = None
    ) -> dict[int, Span] | None:
        """The x span of each column, from the cells of one column only.

        With `frames`, each edge is a share of the width of the cell's table.
        """
        spans: dict[int, Span] = {}
        for cell in cells:
            if cell.colspan != 1:
                continue
            x0, _, x1, _ = cell.polygon.bbox
            if frames is not None:
                left, right = frames[cell.id]
                size = (right - left) or 1.0
                x0, x1 = (x0 - left) / size, (x1 - left) / size
            if cell.col_id in spans:
                left, right = spans[cell.col_id]
                x0, x1 = min(x0, left), max(x1, right)
            spans[cell.col_id] = (x0, x1)
        if len(spans) < width:
            return None
        return spans

    def column_map(
        self,
        narrow: list[TableCell],
        wide: list[TableCell],
        narrow_width: int,
        wide_width: int,
        frames: dict[BlockId, Span] | None,
    ) -> list[int] | None:
        """The column of the wider part that each narrower column overlaps most.

        None when a column overlaps none, or two columns land on one.
        """
        narrow_spans = self.column_spans(narrow, narrow_width, frames)
        wide_spans = self.column_spans(wide, wide_width, frames)
        if narrow_spans is None or wide_spans is None:
            return None
        found: list[int] = []
        for col in range(narrow_width):
            left, right = narrow_spans[col]
            overlaps = [
                min(right, wide_spans[other][1]) - max(left, wide_spans[other][0])
                for other in range(wide_width)
            ]
            best = max(range(wide_width), key=lambda other: overlaps[other])
            if overlaps[best] <= 0 or (found and best <= found[-1]):
                return None
            found.append(best)
        return found

    def columns_align(
        self,
        head: list[TableCell],
        part: list[TableCell],
        width: int,
        frames: dict[BlockId, Span],
    ) -> bool:
        """Each column of one part overlaps the same column of the other."""
        head_spans = self.column_spans(head, width, frames)
        part_spans = self.column_spans(part, width, frames)
        if head_spans is None or part_spans is None:
            return False
        return all(
            min(head_spans[col][1], part_spans[col][1])
            > max(head_spans[col][0], part_spans[col][0])
            for col in range(width)
        )

    @staticmethod
    def remap_columns(cells: list[TableCell], column_map: list[int]) -> None:
        for cell in cells:
            last = min(cell.col_id + cell.colspan, len(column_map)) - 1
            start = column_map[cell.col_id]
            cell.colspan = column_map[last] - start + 1
            cell.col_id = start

    def fillers(
        self,
        cells: list[TableCell],
        col: int,
        span: Span,
        frames: dict[BlockId, Span] | None,
    ) -> list[tuple[TableCell, Span]]:
        """An empty cell for each row of `cells` that no cell covers at `col`.

        Each filler comes with the x span of the table of its row. With
        `frames`, `span` is a share of that width.
        """
        first = min(cell.row_id for cell in cells)
        end = max(cell.row_id + cell.rowspan for cell in cells)
        fillers = []
        for row_id in range(first, end):
            covering = [
                cell
                for cell in cells
                if cell.row_id <= row_id < cell.row_id + cell.rowspan
            ]
            if not covering or any(
                cell.col_id <= col < cell.col_id + cell.colspan for cell in covering
            ):
                continue
            own = [cell for cell in covering if cell.row_id == row_id] or covering
            boxes = [cell.polygon.bbox for cell in own]
            top = min(box[1] for box in boxes)
            bottom = max(box[3] for box in boxes)
            frame = self.frames[own[0].id]
            left, right = span
            if frames is not None:
                size = frame[1] - frame[0]
                left, right = frame[0] + left * size, frame[0] + right * size
            filler = TableCell(
                polygon=PolygonBox.from_bbox([left, top, right, bottom]),
                text_lines=[],
                rowspan=1,
                colspan=1,
                row_id=row_id,
                col_id=col,
                is_header=any(cell.is_header for cell in own),
                header_row=any(cell.header_row for cell in own),
                page_id=own[0].page_id,
            )
            fillers.append((filler, frame))
        return fillers

    @staticmethod
    def rows(cells: list[TableCell]) -> list[Row]:
        by_row: dict[int, Row] = {}
        for cell in cells:
            by_row.setdefault(cell.row_id, []).append(cell)
        return [
            sorted(by_row[row_id], key=lambda cell: cell.col_id)
            for row_id in sorted(by_row)
        ]

    @staticmethod
    def cell_text(cell: TableCell) -> str:
        return " ".join(" ".join(cell.text_lines or []).split())

    def has_text(self, row: Row) -> bool:
        return any(self.cell_text(cell) for cell in row)

    def repeats_columns(self, row: Row) -> bool:
        """The row is two copies or more of one run of cells, two cells or wider."""
        names = [(cell.colspan, self.cell_text(cell)) for cell in row]
        width = len(names)
        for size in range(2, width // 2 + 1):
            if width % size or not any(text for _, text in names[:size]):
                continue
            if all(names[col] == names[col % size] for col in range(size, width)):
                return True
        return False

    def data_rows(
        self, rows: list[Row], row_map: list[int], data: list[Row], data_map: list[int]
    ) -> int:
        """How many of the first `rows` read as data; 0 when the first does not.

        A row that fills only the first column, a label, reads as data with
        the first later row that fills another column. The maps give the
        columns on the wider layout.
        """
        columns: dict[int, list[str]] = {}
        for data_row in data:
            for cell in data_row:
                text = self.cell_text(cell)
                if text and cell.colspan == 1:
                    columns.setdefault(data_map[cell.col_id], []).append(text)
        for count, row in enumerate(rows, 1):
            form = self.reads_as_data(row, row_map, columns)
            if form:
                return count
            label = all(
                not row_map[cell.col_id] for cell in row if self.cell_text(cell)
            )
            if form is None or not label:
                return 0
        return 0

    def reads_as_data(
        self, row: Row, row_map: list[int], columns: dict[int, list[str]]
    ) -> bool | None:
        """Whether each filled cell of `row` has the form of its column.

        A column holds numbers, one code in every row, or text; text and a
        cell over several columns take any form. None when a cell breaks the
        form of its column, False when no filled cell falls under a column
        of numbers or of a code.
        """
        typed = False
        for cell in row:
            text = self.cell_text(cell)
            if not text or cell.colspan != 1:
                continue
            values = columns.get(row_map[cell.col_id])
            if not values:
                return None
            if self.holds_numbers(values):
                if not is_number_value(text, placeholder=True):
                    return None
                typed = True
            elif len(values) > 1 and len(set(values)) == 1:
                if text != values[0]:
                    return None
                typed = True
        return typed

    def edges_agree(
        self,
        document: Document,
        head: list[TableCell],
        part: list[TableCell],
        width: int,
    ) -> bool:
        """Each column edge of `part` stands where the page before has it."""
        page_id = max(cell.page_id for cell in head)
        head_spans = self.column_spans(
            [cell for cell in head if cell.page_id == page_id], width
        )
        part_spans = self.column_spans(part, width)
        if head_spans is None or part_spans is None:
            return False
        limit = document.get_page(page_id).polygon.width * self.edge_tolerance
        return all(
            abs(head_edge - part_edge) <= limit
            for col in range(width)
            for head_edge, part_edge in zip(
                head_spans[col], part_spans[col], strict=True
            )
        )

    def continues_phrases(
        self, head_rows: list[Row], head_data: list[Row], part_rows: list[Row]
    ) -> bool:
        """Whether the first row of the part is one more row of phrases.

        A cell that repeats a header cell, words over numbers or codes, or
        words in a column of numbers mark a header of its own.
        """
        first = self.texts_by_column(part_rows[:1])
        below = self.texts_by_column(part_rows[1:])
        data = self.texts_by_column(
            [cell for cell in row if cell.colspan == 1] for row in head_data
        )
        headers = self.texts_by_column(
            row
            for index, row in enumerate(head_rows)
            if not index or any(cell.header_row for cell in row)
        )
        for col, texts in first.items():
            if set(texts) & set(headers.get(col, [])):
                return False
            codes = [self.is_code(value) for value in below.get(col, [])]
            if (
                codes
                and not all(self.is_code(text) for text in texts)
                and sum(codes) >= self.number_share * len(codes)
            ):
                return False
        if any(
            cell.colspan == 1
            and (text := self.cell_text(cell))
            and not is_number_value(text, placeholder=True)
            # A range such as `4-7` is no header word
            and not any(char.isdigit() for char in text)
            and self.holds_numbers(data.get(cell.col_id, []))
            for cell in part_rows[0]
        ):
            return False
        return any(
            cell.colspan == 1
            and self.word_count(self.cell_text(cell)) >= self.phrase_words
            and cell.col_id in data
            and median(map(self.word_count, data[cell.col_id])) >= self.phrase_words
            for cell in part_rows[0]
        )

    def texts_by_column(self, rows: Iterable[Row]) -> dict[int, list[str]]:
        """The filled cells of the rows by their first column."""
        texts: dict[int, list[str]] = {}
        for row in rows:
            for cell in row:
                if text := self.cell_text(cell):
                    texts.setdefault(cell.col_id, []).append(text)
        return texts

    @staticmethod
    def is_code(text: str) -> bool:
        return "<math" not in text and (
            is_number_value(text, placeholder=True)
            or CODE_RE.fullmatch(text) is not None
        )

    @staticmethod
    def word_count(text: str) -> int:
        text = MARKUP_RE.sub("", text)
        return len(WORD_RE.findall(text)) + len(IDEOGRAPH_RE.findall(text)) // 2

    def holds_numbers(self, values: list[str]) -> bool:
        """A column of placeholders alone holds no numbers."""
        if not any(is_number_value(value) for value in values):
            return False
        numbers = sum(is_number_value(value, placeholder=True) for value in values)
        if len(values) < MAJORITY_MIN_VALUES:
            return numbers == len(values)
        return numbers >= self.number_share * len(values)

    def row_key(self, row: Row, column_map: list[int]) -> list[tuple[int, int, str]]:
        """The cells of the row as (column, span, text) on the wider layout."""
        key = []
        for cell in row:
            last = min(cell.col_id + cell.colspan, len(column_map)) - 1
            start = column_map[cell.col_id]
            key.append((start, column_map[last] - start + 1, self.cell_text(cell)))
        return key
