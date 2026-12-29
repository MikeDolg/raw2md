import re
from collections import Counter, defaultdict
from copy import deepcopy
from typing import Annotated

import numpy as np
from PIL import Image

from raw2md_engine.marker.builders.ocr import (
    RULE_GLYPHS,
    accept_font_reading,
    accept_formula_reading,
    has_formula_sign,
)
from raw2md_engine.marker.logger import get_logger
from raw2md_engine.marker.processors import BaseProcessor
from raw2md_engine.marker.schema import BlockTypes
from raw2md_engine.marker.schema.blocks.basetable import BaseTable
from raw2md_engine.marker.schema.blocks.tablecell import TableCell
from raw2md_engine.marker.schema.blocks.toc import TableOfContents
from raw2md_engine.marker.schema.document import Document
from raw2md_engine.marker.schema.groups.page import PageGroup
from raw2md_engine.marker.schema.polygon import PolygonBox
from raw2md_engine.marker.util import (
    SOFT_HYPHEN,
    fix_text_keep_width,
    matrix_intersection_area,
    unwrap_math,
)
from raw2md_engine.marker.utils.image import is_blank_cell, stroke_mask
from raw2md_engine.pdftext.extraction import table_output
from raw2md_engine.surya.detection.ppocr import PPOCRDetectionPredictor
from raw2md_engine.surya.detection.schema import TextDetectionResult
from raw2md_engine.surya.recognition.schema import TextLine
from raw2md_engine.surya.recognition.xiaomi import (
    TEXT_TASK,
    XiaomiRecognitionPredictor,
    to_tag_stream,
)
from raw2md_engine.surya.table_rec.columns import fit_borders
from raw2md_engine.surya.table_rec.grid import build_grid
from raw2md_engine.surya.table_rec.schema import TableCell as SuryaTableCell
from raw2md_engine.surya.table_rec.schema import TableResult
from raw2md_engine.surya.table_rec.table_transformer import TableTransformerPredictor

logger = get_logger()

_EDGE_RULES = re.compile(f"^[\\s{RULE_GLYPHS}]+|[\\s{RULE_GLYPHS}]+$")
# Bars glued to a lettered value on both sides: an absolute value whose math
# tags the recognition step already dropped, not two rules.
_ABSOLUTE_VALUE = re.compile(r"^\|(?=\S)[^|]*[^\W\d_][^|]*(?<=\S)\|$")

# Two lines stand in one row when their middles differ by less than this share
# of the lower line height.
_ROW_SHIFT = 0.4


def _words(chars: list) -> list:
    """The (start, end) indices of each run of characters without a space."""
    words = []
    start = None
    for i, char in enumerate(chars + [{"char": " "}]):
        if char["char"].strip():
            if start is None:
                start = i
        elif start is not None:
            words.append((start, i))
            start = None
    return words


def _is_numeric_run(chars: list) -> bool:
    """Two words or more, each with a digit: the values of several columns."""
    words = _words(chars)
    return len(words) >= 2 and all(
        any(c["char"].isdigit() for c in chars[s:e]) for s, e in words
    )


def _union(boxes: list) -> list:
    return [
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    ]


def _row_frames(lines: np.ndarray, areas: np.ndarray) -> np.ndarray:
    """The lines with the common height of the lines beside them in one cell.

    Two parts of one row can lie on both sides of a cell boundary by a pixel.
    With one height they go to one cell, and no part cuts the other.
    """
    heights = lines[:, 3] - lines[:, 1]
    middles = (lines[:, 1] + lines[:, 3]) / 2
    beside = np.abs(middles[:, None] - middles) < _ROW_SHIFT * np.minimum(
        heights[:, None], heights
    )
    beside &= areas @ areas.T > 0
    np.fill_diagonal(beside, True)
    rows = lines.copy()
    rows[:, 1] = np.where(beside, lines[:, 1], np.inf).min(axis=1)
    rows[:, 3] = np.where(beside, lines[:, 3], -np.inf).max(axis=1)
    return rows


def _fit_widths(
    cells: list, lines: np.ndarray, middles: np.ndarray, row_owners: list
) -> None:
    """Put each line on a column border whole into the cell with its larger part.

    A line wider than that cell, or with less than half of its width in it,
    runs over columns and moves no border. Nor does a line whose height went to
    another cell: the crop of the wider part can miss a piece of it. A cell
    that gives up a line keeps its own lines whole. A cell left without a
    width is empty.
    """
    if not cells:
        return
    left, top, right, bottom = np.array([cell.bbox for cell in cells], float).T
    shown = np.minimum(lines[:, 2:3], right) - np.maximum(lines[:, 0:1], left)
    beside = (top <= middles[:, None]) & (middles[:, None] <= bottom)
    shown = np.where(beside, shown.clip(0), 0)
    owners = shown.argmax(axis=1)
    widths = lines[:, 2] - lines[:, 0]
    whole = (widths <= (right - left)[owners]) & (2 * shown.max(axis=1) >= widths)
    whole &= shown.any(axis=1)
    whole &= [cells[o] is h for o, h in zip(owners, row_owners, strict=True)]

    x0, x1 = left.copy(), right.copy()
    for i in np.flatnonzero(whole):
        before = (shown[i] > 0) & (right <= left[owners[i]])
        after = (shown[i] > 0) & (left >= right[owners[i]])
        x1[before] = np.minimum(x1[before], lines[i, 0])
        x0[after] = np.maximum(x0[after], lines[i, 2])
    for i in np.flatnonzero(whole):
        x0[owners[i]] = min(x0[owners[i]], lines[i, 0])
        x1[owners[i]] = max(x1[owners[i]], lines[i, 2])

    for cell, a, b in zip(cells, x0.tolist(), x1.tolist(), strict=True):
        if a < b:
            _, y0, _, y1 = cell.bbox
            cell.polygon = [[a, y0], [b, y0], [b, y1], [a, y1]]
        else:
            cell.text_lines = []


class TableProcessor(BaseProcessor):
    """
    A processor for recognizing tables in the document.
    """

    block_types = (BlockTypes.Table, BlockTypes.TableOfContents, BlockTypes.Form)
    table_rec_batch_size: Annotated[
        int,
        "The batch size to use for the table recognition model.",
        "Default is None, which will use the default batch size for the model.",
    ] = None
    recognition_batch_size: Annotated[
        int,
        "The number of cell crops that the recognition model reads at once.",
        "Default is None, which will use the default batch size for the model.",
    ] = None
    contained_block_types: Annotated[
        list[BlockTypes],
        "Block types to remove if they're contained inside the tables.",
    ] = (BlockTypes.Text, BlockTypes.TextInlineMath)
    row_split_threshold: Annotated[
        float,
        "The percentage of rows that need to be split across the table before row splitting is active.",
    ] = 0.5
    pdftext_workers: Annotated[
        int,
        "The number of workers to use for pdftext.",
    ] = 1
    disable_tqdm: Annotated[
        bool,
        "Whether to disable the tqdm progress bar.",
    ] = False
    filter_tag_list = ["p", "table", "td", "tr", "th", "tbody"]
    disable_ocr: Annotated[bool, "Disable OCR entirely."] = False
    wrap_gap: Annotated[
        float,
        "The largest gap between two lines of one cell value, in heights of",
        "the upper line. Wrapped lines measured 0.0-0.26, merged rows 0.38-0.6.",
    ] = 0.3

    def __init__(
        self,
        recognition_model: XiaomiRecognitionPredictor,
        table_rec_model: TableTransformerPredictor,
        detection_model: PPOCRDetectionPredictor,
        config=None,
    ):
        super().__init__(config)

        self.recognition_model = recognition_model
        self.table_rec_model = table_rec_model
        self.detection_model = detection_model

    def __call__(self, document: Document):
        filepath = document.filepath  # Path to original pdf file

        table_data = []
        for page in document.pages:
            for block in self.table_blocks(document, page):
                if block.block_type == BlockTypes.Table:
                    block.polygon = block.polygon.expand(0.01, 0.01)
                image = block.get_image(document, highres=True)
                image_poly = block.polygon.rescale(
                    (page.polygon.width, page.polygon.height),
                    page.get_image(highres=True).size,
                )

                table_data.append(
                    {
                        "block_id": block.id,
                        "page_id": page.page_id,
                        "table_image": image,
                        "table_bbox": image_poly.bbox,
                        "img_size": page.get_image(highres=True).size,
                        "ocr_block": page.text_extraction_method == "surya",
                        "common_letters": page.common_letters
                        if block.block_type == BlockTypes.Table
                        else None,
                        "misread_fonts": page.misread_fonts,
                    }
                )

        # Detect tables and cells
        self.table_rec_model.disable_tqdm = self.disable_tqdm
        tables: list[TableResult] = self.table_rec_model(
            [t["table_image"] for t in table_data],
            batch_size=self.table_rec_batch_size,
        )
        assert len(tables) == len(table_data), (
            "Number of table results should match the number of tables"
        )

        # Assign cell text if we don't need OCR
        # We do this at a line level
        extract_blocks = [t for t in table_data if not t["ocr_block"]]
        self.assign_pdftext_lines(
            extract_blocks, filepath
        )  # Handle tables where good text exists in the PDF
        self.snap_to_text_layer(tables, table_data)
        self.assign_text_to_cells(tables, table_data)
        readings = self.reread_cells(tables, table_data)

        # Assign OCR lines if needed - we do this at a cell level
        self.assign_ocr_lines(tables, table_data)

        # The rows that the table model flags as headers, by row id.
        header_rows = [
            {row.row_id for row in table.rows if row.is_header} for table in tables
        ]
        self.finalize_cells(tables, header_rows, readings)

        # Assign table cells to the table
        table_idx = 0
        for page in document.pages:
            for block in self.table_blocks(document, page):
                block.structure = []  # Remove any existing lines, spans, etc.
                cells: list[SuryaTableCell] = tables[table_idx].cells
                for cell in cells:
                    # Rescale the cell polygon to the page size
                    cell_polygon = PolygonBox(polygon=cell.polygon).rescale(
                        page.get_image(highres=True).size, page.polygon.size
                    )

                    # Rescale cell polygon to be relative to the page instead of the table
                    for corner in cell_polygon.polygon:
                        corner[0] += block.polygon.bbox[0]
                        corner[1] += block.polygon.bbox[1]

                    cell_block = TableCell(
                        polygon=cell_polygon,
                        text_lines=[line["text"] for line in cell.text_lines or []],
                        rowspan=cell.rowspan,
                        colspan=cell.colspan,
                        row_id=cell.row_id,
                        col_id=cell.col_id,
                        is_header=bool(cell.is_header),
                        header_row=cell.row_id in header_rows[table_idx],
                        page_id=page.page_id,
                    )
                    page.add_full_block(cell_block)
                    block.add_structure(cell_block)
                table_idx += 1

        # Clean out other blocks inside the table
        # This can happen with stray text blocks inside the table post-merging
        for page in document.pages:
            child_contained_blocks = page.contained_blocks(
                document, self.contained_block_types
            )
            for block in page.contained_blocks(document, self.block_types):
                intersections = matrix_intersection_area(
                    [c.polygon.bbox for c in child_contained_blocks],
                    [block.polygon.bbox],
                )
                for child, intersection in zip(child_contained_blocks, intersections):
                    # Adjust this to percentage of the child block that is enclosed by the table
                    intersection_pct = intersection / max(child.polygon.area, 1)
                    if intersection_pct > 0.95 and child.id in page.structure:
                        page.structure.remove(child.id)

    def table_blocks(self, document: Document, page: PageGroup) -> list[BaseTable]:
        """The blocks of the page to read as tables: no contents that is a list."""
        return [
            block
            for block in page.contained_blocks(document, self.block_types)
            if not (isinstance(block, TableOfContents) and block.entries is not None)
        ]

    def finalize_cells(
        self,
        tables: list[TableResult],
        header_rows: list[set[int]],
        readings: list[tuple[SuryaTableCell, list[str]]],
    ):
        """Clean the cell texts, split the merged rows, then put the readings in.

        The layer alone decides the grid: a reading can wrap a value or join
        two lines, so it must not take part in the row split.
        """
        self.finalize_table_text(tables)
        for cell, lines in readings:
            count = len(cell.text_lines)
            read = self.finalize_cell_text(
                cell.model_copy(update={"text_lines": [{"text": t} for t in lines]})
            )
            # The mark follows its line into the cells of a split row.
            for index, line in enumerate(cell.text_lines):
                line["reading"] = (read, index, count)
        self.split_combined_rows(tables, header_rows)
        for table in tables:
            for cell in table.cells:
                self.apply_reading(cell)

    @staticmethod
    def apply_reading(cell: SuryaTableCell):
        marked = [line for line in cell.text_lines or [] if "reading" in line]
        if not marked:
            return
        read, index, count = marked[0]["reading"]
        if len(marked) == count:
            cell.text_lines = [{"text": text} for text in read]
        elif len(read) == count:
            # A split cell holds one line; the reading gives the same one.
            cell.text_lines = [{"text": read[index]}]

    def finalize_table_text(self, tables: list[TableResult]):
        # The wrapped lines of a cell join while the lines keep their frames,
        # before the row split, so that the split counts values, not lines.
        for table in tables:
            widths = self.column_text_widths(table.cells)
            for cell in table.cells:
                width = widths.get((cell.col_id, cell.colspan))
                cell.text_lines = [
                    {"text": text} for text in self.finalize_cell_text(cell, width)
                ]

    def finalize_cell_text(self, cell: SuryaTableCell, column_width=None):
        fixed_text = []
        previous = None
        text_lines = cell.text_lines or []
        for line in text_lines:
            text = line["text"].strip()
            if not text or text == ".":
                continue
            # Remove mathbf formatting if there is only digits with decimals/commas/currency symbols inside
            text = re.sub(r"\\mathbf\{([0-9.,$€£]+)\}", r"<b>\1</b>", text)
            # Drop empty tags like \overline{}
            text = re.sub(r"\\[a-zA-Z]+\{\s*\}", "", text)
            # Drop \phantom{...} (remove contents too)
            text = re.sub(r"\\phantom\{.*?\}", "", text)
            # Drop \quad
            text = re.sub(r"\\quad", "", text)
            # Drop \,
            text = re.sub(r"\\,", "", text)
            # Unwrap \mathsf{...}
            text = re.sub(r"\\mathsf\{([^}]*)\}", r"\1", text)
            # Handle unclosed tags: keep contents, drop the command
            text = re.sub(r"\\[a-zA-Z]+\{([^}]*)$", r"\1", text)
            # If the whole string is \text{...} → unwrap
            text = re.sub(r"^\s*\\text\{([^}]*)\}\s*$", r"\1", text)

            # In case the above steps left no more latex math - We can unwrap
            text = unwrap_math(text)
            text = self.normalize_spaces(fix_text_keep_width(text))
            if (
                previous is not None
                and text
                and fixed_text[-1]
                and self.wraps(previous, line, column_width)
            ):
                head = fixed_text[-1]
                # The text layer marks a hyphen at the end of a line with \x02.
                if previous["text"].rstrip().endswith("\x02") and head[-1] != "-":
                    head += "-"
                fixed_text[-1] = self.join_wrapped(head, text)
            else:
                fixed_text.append(text)
            previous = line
        return fixed_text

    @staticmethod
    def column_text_widths(cells) -> dict:
        # The text width of a column is its widest line. A line counts at most
        # the width of its cell: a row label can run over the next columns. A
        # cell that spans columns measures against the cells of the same span.
        widths = {}
        for cell in cells:
            for line in cell.text_lines or []:
                if "bbox" not in line or not line["text"].strip():
                    continue
                key = (cell.col_id, cell.colspan)
                width = min(
                    line["bbox"][2] - line["bbox"][0], cell.bbox[2] - cell.bbox[0]
                )
                widths[key] = max(widths.get(key, 0), width)
        return widths

    def wraps(self, line: dict, next_line: dict, column_width) -> bool:
        # A line wraps onto the next one when the first word of the next line,
        # with its space, would not fit into the room left on the line.
        if column_width is None or "bbox" not in line or "bbox" not in next_line:
            return False
        box, next_box = line["bbox"], next_line["bbox"]
        # A piece beside the line on the same row is no wrap, and neither is a
        # line farther below than the leading of a paragraph: the rows that
        # the table model merges into one cell keep their padding.
        gap = next_box[1] - box[3]
        if gap < -(box[3] - box[1]) / 2 or gap > self.wrap_gap * (box[3] - box[1]):
            return False
        # A wrapped line stands under the line. A cell that the table model
        # merged across columns holds the next value in another column.
        if next_box[0] >= box[2] or next_box[2] <= box[0]:
            return False
        next_text = next_line["text"].strip()
        # A bullet opens an item of its own.
        if next_text[0] in "•▪◦‣":
            return False
        char_width = (next_box[2] - next_box[0]) / len(next_text)
        word_width = (len(next_text.split()[0]) + 1) * char_width
        room = column_width - (box[2] - box[0])
        return word_width > room

    @staticmethod
    def join_wrapped(text: str, tail: str) -> str:
        # A hyphen at the end of a word becomes a soft hyphen before a
        # lowercase letter and stays, without a space, before a capital or a
        # digit.
        if len(text) > 1 and text[-1] == "-" and text[-2].isalnum():
            if tail[0].islower():
                return text[:-1] + SOFT_HYPHEN + tail
            return text + tail
        return f"{text} {tail}"

    @staticmethod
    def normalize_spaces(text):
        space_chars = [
            "\u2003",  # em space
            "\u2002",  # en space
            "\u00a0",  # non-breaking space
            "\u200b",  # zero-width space
            "\u3000",  # ideographic space
        ]
        for space in space_chars:
            text = text.replace(space, " ")
        return text

    def split_combined_rows(
        self, tables: list[TableResult], header_rows: list[set[int]]
    ):
        """Split up rows that were combined; `header_rows` follows the new row ids."""
        for table, headers in zip(tables, header_rows, strict=True):
            if len(table.cells) == 0:
                # Skip empty tables
                continue
            unique_rows = sorted(list(set([c.row_id for c in table.cells])))
            row_info = []
            for row in unique_rows:
                # Cells in this row
                # Deepcopy is because we do an in-place mutation later, and that can cause rows to shift to match rows in unique_rows
                # making them be processed twice
                row_cells = deepcopy([c for c in table.cells if c.row_id == row])
                rowspans = [c.rowspan for c in row_cells]
                line_lens = [
                    len(c.text_lines) if isinstance(c.text_lines, list) else 1
                    for c in row_cells
                ]

                # Other cells that span into this row
                rowspan_cells = [
                    c
                    for c in table.cells
                    if c.row_id != row and c.row_id + c.rowspan > row > c.row_id
                ]
                should_split_entire_row = all(
                    [
                        len(row_cells) > 1,
                        len(rowspan_cells) == 0,
                        all([rowspan == 1 for rowspan in rowspans]),
                        all([line_len > 1 for line_len in line_lens]),
                        all([line_len == line_lens[0] for line_len in line_lens]),
                    ]
                )
                line_lens_counter = Counter(line_lens)
                counter_keys = sorted(list(line_lens_counter.keys()))
                should_split_partial_row = all(
                    [
                        len(row_cells) > 3,  # Only split if there are more than 3 cells
                        len(rowspan_cells) == 0,
                        all([r == 1 for r in rowspans]),
                        len(line_lens_counter) == 2
                        and counter_keys[0] <= 1
                        and counter_keys[1] > 1
                        and line_lens_counter[counter_keys[0]]
                        == 1,  # Allow a single column with a single line - keys are the line lens, values are the counts
                    ]
                )
                should_split = should_split_entire_row or should_split_partial_row
                row_info.append(
                    {
                        "should_split": should_split,
                        "row_cells": row_cells,
                        "line_lens": line_lens,
                    }
                )

            # Don't split if we're not splitting most of the rows in the table.  This avoids splitting stray multiline rows.
            if (
                sum([r["should_split"] for r in row_info]) / len(row_info)
                < self.row_split_threshold
            ):
                continue

            new_cells = []
            new_headers = set()
            shift_up = 0
            max_cell_id = max([c.cell_id for c in table.cells])
            new_cell_count = 0
            for row, item_info in zip(unique_rows, row_info):
                max_lines = max(item_info["line_lens"])
                if row in headers:
                    # Only the first of the new rows is a header
                    new_headers.add(row + shift_up)
                if item_info["should_split"]:
                    for i in range(max_lines):
                        for cell in item_info["row_cells"]:
                            # Calculate height based on number of splits
                            split_height = cell.bbox[3] - cell.bbox[1]
                            current_bbox = [
                                cell.bbox[0],
                                cell.bbox[1] + i * split_height,
                                cell.bbox[2],
                                cell.bbox[1] + (i + 1) * split_height,
                            ]

                            line = (
                                [cell.text_lines[i]]
                                if cell.text_lines and i < len(cell.text_lines)
                                else None
                            )
                            cell_id = max_cell_id + new_cell_count
                            new_cells.append(
                                SuryaTableCell(
                                    polygon=current_bbox,
                                    text_lines=line,
                                    rowspan=1,
                                    colspan=cell.colspan,
                                    row_id=cell.row_id + shift_up + i,
                                    col_id=cell.col_id,
                                    is_header=cell.is_header
                                    and i == 0,  # Only first line is header
                                    within_row_id=cell.within_row_id,
                                    cell_id=cell_id,
                                )
                            )
                            new_cell_count += 1

                    # For each new row we add, shift up subsequent rows
                    # The max is to account for partial rows
                    shift_up += max_lines - 1
                else:
                    for cell in item_info["row_cells"]:
                        cell.row_id += shift_up
                        new_cells.append(cell)

            # Only update the cells if we added new cells
            if len(new_cells) > len(table.cells):
                table.cells = new_cells
                headers.clear()
                headers.update(new_headers)

    def snap_to_text_layer(self, tables: list[TableResult], table_data: list):
        # A table with a text layer builds its grid again from the boxes of
        # the model, with each boundary off the lines and the words of the
        # layer, so that no boundary cuts a value between two cells. A body
        # row that holds two rows of the layer splits, unless the lower lines
        # wrap the values above by the test of the cell text. A line that is
        # not a run of numbers is one value: it joins the cells of one row
        # that it crosses.
        for idx, (table, data) in enumerate(zip(tables, table_data, strict=True)):
            if data["ocr_block"]:
                continue
            lines = data["table_text_lines"]
            tables[idx] = build_grid(
                table.detections,
                data["table_image"].size,
                line_boxes=[line["bbox"] for line in lines],
                word_boxes=[box for line in lines for box in self.word_boxes(line)],
                value_lines=[
                    self.word_boxes(line)
                    for line in lines
                    if not _is_numeric_run(line.get("chars") or [])
                ],
                text_lines=lines,
                wraps=self.wraps,
            )

    @staticmethod
    def word_boxes(text_line: dict) -> list:
        # A line without the boxes of its characters counts as one word.
        chars = text_line.get("chars") or []
        boxes = [_union([c["bbox"] for c in chars[s:e]]) for s, e in _words(chars)]
        return boxes or [text_line["bbox"]]

    def assign_text_to_cells(self, tables: list[TableResult], table_data: list):
        for table_result, table_page_data in zip(tables, table_data):
            if table_page_data["ocr_block"]:
                continue

            table_cells: list[SuryaTableCell] = table_result.cells
            table_cell_bboxes = [c.bbox for c in table_cells]
            table_text_lines = [
                piece
                for text_line in table_page_data["table_text_lines"]
                for piece in self.split_text_line_at_cells(text_line, table_cell_bboxes)
            ]
            text_line_bboxes = [t["bbox"] for t in table_text_lines]

            intersection_matrix = matrix_intersection_area(
                text_line_bboxes, table_cell_bboxes
            )

            cell_text = defaultdict(list)
            for text_line_idx, table_text_line in enumerate(table_text_lines):
                intersections = intersection_matrix[text_line_idx]
                if intersections.sum() == 0:
                    continue

                max_intersection = intersections.argmax()
                cell_text[max_intersection].append(table_text_line)

            for k in cell_text:
                # TODO: see if the text needs to be sorted (based on rotation)
                text = cell_text[k]
                assert all("text" in t for t in text), "All text lines must have text"
                assert all("bbox" in t for t in text), "All text lines must have a bbox"
                table_cells[k].text_lines = text

    def reread_cells(
        self, tables: list[TableResult], table_data: list
    ) -> list[tuple[SuryaTableCell, list[str]]]:
        """Read again each cell whose layer text is likely wrong.

        The table keeps the grid and the other values of its layer. In a scan
        table the layer of a cell can look like a formula, and the reading must
        hold one, as for a text block. In any table a cell can hold a font
        whose letters are wrong, and it takes any clean reading.
        Returns the accepted readings with their cells.
        """
        if self.disable_ocr:
            return []
        table_cells = [
            (data["table_image"], cells, accept)
            for table, data in zip(tables, table_data, strict=True)
            # Only a scan table has formula cells, and no scan has misread fonts.
            for cells, accept in (
                (
                    self.formula_cells(table, data),
                    lambda reading, _: accept_formula_reading(reading),
                ),
                (self.misread_font_cells(table, data), accept_font_reading),
            )
            if cells
        ]
        if not table_cells:
            return []

        self.recognition_model.disable_tqdm = self.disable_tqdm
        results = self.get_ocr_results(
            table_images=[image for image, _, _ in table_cells],
            ocr_polys=[
                [self.cell_with_its_lines(cell, image) for cell in cells]
                for image, cells, _ in table_cells
            ],
        )
        return [
            (cell, [line["text"] for line in self.reading_lines(reading.text)])
            for (_, cells, accept), result in zip(table_cells, results, strict=True)
            for cell, reading in zip(cells, result.text_lines, strict=True)
            if accept(reading, "".join(line["text"] for line in cell.text_lines))
        ]

    @staticmethod
    def formula_cells(table: TableResult, data: dict) -> list[SuryaTableCell]:
        common = data["common_letters"]
        if data["ocr_block"] or common is None:
            return []
        return [
            cell
            for cell in table.cells
            if any(
                has_formula_sign(line["text"], common) for line in cell.text_lines or []
            )
        ]

    @staticmethod
    def misread_font_cells(table: TableResult, data: dict) -> list[SuryaTableCell]:
        if data["ocr_block"] or not data["misread_fonts"]:
            return []
        return [
            cell
            for cell in table.cells
            if any(
                char["font"] in data["misread_fonts"] and char["char"].strip()
                for line in cell.text_lines or []
                for char in line["chars"]
            )
        ]

    @staticmethod
    def cell_with_its_lines(cell: SuryaTableCell, image: Image.Image) -> SuryaTableCell:
        """A copy of the cell, wide enough for its layer lines.

        A line can reach over the edge of its cell, and a crop of the cell
        alone would cut off the end of the value.
        """
        x0, y0, x1, y1 = _union(
            [cell.bbox, *(line["bbox"] for line in cell.text_lines)]
        )
        x0, y0 = max(x0, 0), max(y0, 0)
        x1, y1 = min(x1, image.width), min(y1, image.height)
        wide = cell.model_copy(deep=True)
        wide.polygon = [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]
        return wide

    @staticmethod
    def split_text_line_at_cells(text_line: dict, cell_bboxes: list) -> list:
        # pdftext joins the values of columns closer than its gap threshold into
        # one run. A run of numeric words splits between words, so a word stays
        # whole. Text stays whole: a header line often spans cells that the table
        # model did not merge.
        chars = text_line.get("chars") or []
        if not _is_numeric_run(chars):
            return [text_line]
        words = _words(chars)

        word_bboxes = [_union([c["bbox"] for c in chars[s:e]]) for s, e in words]
        areas = matrix_intersection_area(word_bboxes, cell_bboxes)
        word_cells = [int(a.argmax()) if a.sum() > 0 else None for a in areas]
        if len(set(word_cells) - {None}) < 2:
            return [text_line]

        # A word outside every cell joins its neighbour.
        known = [c for c in word_cells if c is not None]
        last = known[0]
        for i, cell in enumerate(word_cells):
            if cell is None:
                word_cells[i] = last
            else:
                last = cell

        pieces = []
        for (s, e), cell in zip(words, word_cells):
            if pieces and pieces[-1][2] == cell:
                pieces[-1][1] = e
            else:
                pieces.append([s, e, cell])
        return [
            {
                "text": "".join(c["char"] for c in chars[s:e]),
                "bbox": _union([c["bbox"] for c in chars[s:e]]),
                "chars": chars[s:e],
            }
            for s, e, _ in pieces
        ]

    def assign_pdftext_lines(self, extract_blocks: list, filepath: str):
        table_inputs = []
        unique_pages = list(set([t["page_id"] for t in extract_blocks]))
        if len(unique_pages) == 0:
            return

        for page in unique_pages:
            tables = []
            img_size = None
            for block in extract_blocks:
                if block["page_id"] == page:
                    tables.append(block["table_bbox"])
                    img_size = block["img_size"]

            table_inputs.append({"tables": tables, "img_size": img_size})
        cell_text = table_output(
            filepath,
            table_inputs,
            page_range=unique_pages,
            workers=self.pdftext_workers,
        )
        assert len(cell_text) == len(unique_pages), (
            "Number of pages and table inputs must match"
        )

        for pidx, (page_tables, pnum) in enumerate(zip(cell_text, unique_pages)):
            table_idx = 0
            for block in extract_blocks:
                if block["page_id"] == pnum:
                    table_text = page_tables[table_idx]
                    if len(table_text) == 0:
                        block["ocr_block"] = (
                            True  # Re-OCR the block if pdftext didn't find any text
                        )
                    else:
                        block["table_text_lines"] = page_tables[table_idx]
                    table_idx += 1
            assert table_idx == len(page_tables), (
                "Number of tables and table inputs must match"
            )

    def align_table_cells(
        self, table: TableResult, table_detection_result: TextDetectionResult
    ):
        """Fit the frame of each cell to the detected lines before its read.

        A cell grows over the lines that lie mostly in it and gives up the
        lines of the rows above and below. A line of its own row, whose middle
        lies in the height of the cell, never cuts it: the line of a wide value
        reaches into the next cell. A cell that shows only the edges of the
        lines of other rows is empty. Then a value on a column border goes
        whole to one cell.
        """
        if not table_detection_result.bboxes:
            return
        cells = table.cells
        cell_bboxes = [cell.bbox for cell in cells]
        lines = np.array([line.bbox for line in table_detection_result.bboxes], float)
        areas = matrix_intersection_area(lines, cell_bboxes)
        rows = _row_frames(lines, areas)
        middles = (rows[:, 1] + rows[:, 3]) / 2
        row_areas = matrix_intersection_area(rows, cell_bboxes)
        owners = [
            int(row_area.argmax()) if area.any() else None
            for area, row_area in zip(areas, row_areas, strict=True)
        ]

        for cell_idx, cell in enumerate(cells):
            own = [i for i, owner in enumerate(owners) if owner == cell_idx]
            others = [i for i in np.flatnonzero(areas[:, cell_idx]) if i not in own]
            if not own and not others:
                continue
            x0, top, x1, bottom = cell.bbox

            full_y0 = min([top, *(lines[i][1] for i in own)])
            full_y1 = max([bottom, *(lines[i][3] for i in own)])
            y0 = max([full_y0, *(lines[i][3] for i in others if middles[i] <= top)])
            y1 = min([full_y1, *(lines[i][1] for i in others if middles[i] >= bottom)])
            if y0 >= y1:
                y0, y1 = full_y0, full_y1

            if any(y0 <= middles[i] <= y1 for i in [*own, *others]):
                y0, y1 = float(y0), float(y1)
                cell.polygon = [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]
            else:
                cell.text_lines = []

        read = [cell for cell in cells if cell.text_lines is None]
        row_owners = [None if o is None else cells[o] for o in owners]
        _fit_widths(read, lines, middles, row_owners)

    @staticmethod
    def fit_columns(
        table: TableResult, image: Image.Image, detected: TextDetectionResult
    ) -> TableResult:
        """The table with its column borders off the printed words.

        Two columns join at a border that stays on the words of most rows. A
        table whose borders cut no word stays the same object.
        """
        if not detected.bboxes or len(table.cols) < 2:
            return table
        borders = fit_borders(
            table,
            stroke_mask(np.asarray(image)),
            [line.bbox for line in detected.bboxes],
        )
        if borders is None:
            return table
        return build_grid(table.detections, image.size, borders=borders)

    def needs_ocr(self, tables: list[TableResult], table_blocks: list[dict]):
        ocr_idxs = []
        for j, (table_result, table_block) in enumerate(zip(tables, table_blocks)):
            table_cells: list[SuryaTableCell] = table_result.cells
            text_lines_need_ocr = any([tc.text_lines is None for tc in table_cells])
            if (
                table_block["ocr_block"]
                and text_lines_need_ocr
                and not self.disable_ocr
            ):
                logger.debug(
                    f"Table {j} needs OCR, info table block needs ocr: {table_block['ocr_block']}, text_lines {text_lines_need_ocr}"
                )
                ocr_idxs.append(j)

        detection_results: list[TextDetectionResult] = self.detection_model(
            images=[table_blocks[i]["table_image"] for i in ocr_idxs],
        )
        assert len(detection_results) == len(ocr_idxs), (
            "Every OCRed table requires a text detection result"
        )

        for idx, table_detection_result in zip(ocr_idxs, detection_results):
            tables[idx] = self.fit_columns(
                tables[idx], table_blocks[idx]["table_image"], table_detection_result
            )
            self.align_table_cells(tables[idx], table_detection_result)

        ocr_polys = []
        for ocr_idx in ocr_idxs:
            table_cells = tables[ocr_idx].cells
            polys = [tc for tc in table_cells if tc.text_lines is None]
            ocr_polys.append(polys)
        return [tables[idx] for idx in ocr_idxs], ocr_polys, ocr_idxs

    def get_ocr_results(
        self, table_images: list[Image.Image], ocr_polys: list[list[SuryaTableCell]]
    ):
        ocr_polys_bad = []

        for table_image, polys in zip(table_images, ocr_polys):
            table_polys_bad = [
                any(
                    [
                        poly.height < 6,
                        is_blank_cell(table_image.crop(poly.bbox), poly.polygon),
                    ]
                )
                for poly in polys
            ]
            ocr_polys_bad.append(table_polys_bad)

        filtered_polys = []
        for table_polys, table_polys_bad in zip(ocr_polys, ocr_polys_bad):
            filtered_table_polys = []
            for p, is_bad in zip(table_polys, table_polys_bad):
                if is_bad:
                    continue
                polygon = p.polygon
                # Round the polygon
                for corner in polygon:
                    for i in range(2):
                        corner[i] = int(corner[i])

                filtered_table_polys.append(polygon)
            filtered_polys.append(filtered_table_polys)

        ocr_results = to_tag_stream(
            self.recognition_model(
                images=table_images,
                polygons=filtered_polys,
                recognition_batch_size=self.recognition_batch_size,
            ),
            TEXT_TASK,
            self.filter_tag_list,
        )

        # Re-align the predictions to the original length, since we skipped some predictions
        for table_ocr_result, table_polys_bad in zip(ocr_results, ocr_polys_bad):
            updated_lines = []
            idx = 0
            for is_bad in table_polys_bad:
                if is_bad:
                    updated_lines.append(
                        TextLine(
                            text="",
                            polygon=[[0, 0], [0, 0], [0, 0], [0, 0]],
                            confidence=1,
                            chars=[],
                        )
                    )
                else:
                    updated_lines.append(table_ocr_result.text_lines[idx])
                    idx += 1
            table_ocr_result.text_lines = updated_lines

        return ocr_results

    def assign_ocr_lines(self, tables: list[TableResult], table_blocks: list):
        ocr_tables, ocr_polys, ocr_idxs = self.needs_ocr(tables, table_blocks)
        det_images = [
            t["table_image"] for i, t in enumerate(table_blocks) if i in ocr_idxs
        ]
        assert len(det_images) == len(ocr_polys), (
            f"Number of detection images and OCR polygons must match: {len(det_images)} != {len(ocr_polys)}"
        )
        self.recognition_model.disable_tqdm = self.disable_tqdm
        ocr_results = self.get_ocr_results(table_images=det_images, ocr_polys=ocr_polys)

        for result, ocr_res in zip(ocr_tables, ocr_results):
            table_cells: list[SuryaTableCell] = result.cells
            cells_need_text = [tc for tc in table_cells if tc.text_lines is None]

            assert len(cells_need_text) == len(ocr_res.text_lines), (
                "Number of cells needing text and OCR results must match"
            )

            for cell_text, cell_needs_text in zip(ocr_res.text_lines, cells_need_text):
                # Don't need to correct back to image size
                # Table rec boxes are relative to the table
                cell_needs_text.text_lines = self.reading_lines(cell_text.text)

    def reading_lines(self, text: str) -> list[dict]:
        return [{"text": self.strip_edge_rules(t)} for t in text.split("<br>")]

    @staticmethod
    def strip_edge_rules(text: str) -> str:
        # A rule beside the value reads as a bar at the edge of each line; a
        # bar inside a formula sits between the math tags.
        if _ABSOLUTE_VALUE.match(text):
            return text
        return _EDGE_RULES.sub("", text)
