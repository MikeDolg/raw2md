from html import escape
from typing import Annotated

from raw2md.mdtext.seams import joins_without_space
from raw2md_engine.marker.processors import BaseProcessor
from raw2md_engine.marker.processors.table import TableProcessor
from raw2md_engine.marker.schema import BlockTypes
from raw2md_engine.marker.schema.blocks.toc import ContentsEntry, TableOfContents
from raw2md_engine.marker.schema.document import Document
from raw2md_engine.marker.schema.groups.page import PageGroup
from raw2md_engine.marker.util import fix_text_keep_width
from raw2md_engine.marker.utils.contents import (
    NumberDepths,
    entry_depths,
    printed_entries,
)
from raw2md_engine.pdftext.extraction import table_output


class ContentsProcessor(BaseProcessor):
    """
    A processor for reading a table of contents as a nested list of its entries.

    It takes the blocks with a sound text layer. The table processor reads the
    others.
    """

    block_types = (BlockTypes.TableOfContents,)
    pdftext_workers: Annotated[
        int,
        "The number of workers to use for pdftext.",
    ] = 1

    def __call__(self, document: Document):
        numbers = {}
        last_page_id = None
        for page, blocks in self.layer_blocks(document):
            # A contents that opens after a gap counts its sections anew.
            if last_page_id is not None and page.page_id > last_page_id + 1:
                numbers = {}
            last_page_id = page.page_id
            taken = set()
            for block, lines in blocks:
                if not lines or self.is_misread(page, lines):
                    continue
                self.read_layer(block, self.new_lines(lines, taken), numbers)

    def layer_blocks(
        self, document: Document
    ) -> list[tuple[PageGroup, list[tuple[TableOfContents, list[dict]]]]]:
        """The blocks of each page with a text layer, with their lines.

        The frames of the lines are in pixels of the page image.
        """
        pages = []
        inputs = []
        for page in document.pages:
            blocks = page.contained_blocks(document, self.block_types)
            if not blocks or page.text_extraction_method == "surya":
                continue
            size = page.get_image(highres=True).size
            boxes = [block.polygon.rescale(page.polygon.size, size) for block in blocks]
            pages.append((page, blocks))
            inputs.append({"tables": [box.bbox for box in boxes], "img_size": size})
        if not pages:
            return []
        page_lines = table_output(
            document.filepath,
            inputs,
            page_range=[page.page_id for page, _ in pages],
            workers=self.pdftext_workers,
        )
        return [
            (
                page,
                [
                    (block, [self.on_page(line, box) for line in lines])
                    for block, lines, box in zip(
                        blocks, block_lines, data["tables"], strict=True
                    )
                ],
            )
            for (page, blocks), block_lines, data in zip(
                pages, page_lines, inputs, strict=True
            )
        ]

    @staticmethod
    def on_page(line: dict, block_box: list[float]) -> dict:
        x, y = block_box[:2]

        def shift(box):
            return [box[0] + x, box[1] + y, box[2] + x, box[3] + y]

        chars = [{**char, "bbox": shift(char["bbox"])} for char in line["chars"]]
        return {**line, "bbox": shift(line["bbox"]), "chars": chars}

    @staticmethod
    def is_misread(page: PageGroup, lines: list[dict]) -> bool:
        return any(
            char["font"] in page.misread_fonts and char["char"].strip()
            for line in lines
            for char in line["chars"]
        )

    @staticmethod
    def new_lines(lines: list[dict], taken: set) -> list[dict]:
        """The lines that no block before this one holds. Contents blocks overlap."""
        new = []
        for line in lines:
            key = (line["text"], *(round(edge, 1) for edge in line["bbox"]))
            if key not in taken:
                taken.add(key)
                new.append(line)
        return new

    @staticmethod
    def read_layer(
        block: TableOfContents, lines: list[dict], numbers: NumberDepths
    ) -> None:
        entries, tolerance = printed_entries(lines)
        texts = [join_rows(entry.rows) for entry in entries]
        lefts = [entry.left for entry in entries]
        depths = entry_depths(list(zip(texts, lefts, strict=True)), tolerance, numbers)
        block.structure = []
        block.entries = [
            ContentsEntry(html=escape(text, quote=False), depth=depth)
            for text, depth in zip(texts, depths, strict=True)
        ]


def join_rows(rows: list[str]) -> str:
    """The printed rows of one entry as one line of text."""
    text, *tails = [fix_text_keep_width(row) for row in rows]
    for tail in tails:
        if joins_without_space(text, tail):
            text += tail
        else:
            text = TableProcessor.join_wrapped(text, tail)
    return text
