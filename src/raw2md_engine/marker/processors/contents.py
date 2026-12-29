import re
from dataclasses import dataclass, field
from html import escape
from typing import Annotated

import numpy as np
from PIL import Image

from raw2md.mdtext.seams import joins_without_space
from raw2md_engine.marker.processors import BaseProcessor
from raw2md_engine.marker.processors.table import TableProcessor, remove_covered_blocks
from raw2md_engine.marker.schema import BlockTypes
from raw2md_engine.marker.schema.blocks.toc import ContentsEntry, TableOfContents
from raw2md_engine.marker.schema.document import Document
from raw2md_engine.marker.schema.groups.page import PageGroup
from raw2md_engine.marker.util import fix_text_keep_width
from raw2md_engine.marker.utils.contents import (
    INDENT_TOLERANCE,
    NumberDepths,
    entry_depths,
    printed_entries,
)
from raw2md_engine.marker.utils.contents_scan import (
    ScanBand,
    ScanRow,
    clean_entry,
    entry_lefts,
    halve,
    has_ink,
    is_short,
    join_entries,
    level_edges,
    row_height,
    scan_rows,
    settled,
    text_bands,
)
from raw2md_engine.pdftext.extraction import table_output
from raw2md_engine.surya.detection.ppocr import PPOCRDetectionPredictor
from raw2md_engine.surya.recognition.xiaomi import (
    TEXT_TASK,
    XiaomiRecognitionPredictor,
    to_tag_stream,
)

# A block with this share of its area in another block lies inside it.
_INSIDE = 0.9
# The tags that the read of an entry can hold; any other sign is text.
_TAG = re.compile(r"(</?(?:math|sup)(?: display=\"block\")?>)")


@dataclass
class ReadContents:
    """The entries of one block before their depths: the rows and left edges."""

    entries: list[tuple[list[str], float]]
    tolerance: float
    # A read holds the tags of the recognition model; the text layer holds none.
    tagged: bool = False


@dataclass
class ScanBlock:
    """A block that the recognition model reads, with its image."""

    page: PageGroup
    block: TableOfContents
    # The blocks that are read before this one and share a part of it.
    earlier: list[TableOfContents]
    image: Image.Image | None = None
    rows: list[ScanRow] = field(default_factory=list)
    bands: list[ScanBand] = field(default_factory=list)


class ContentsProcessor(BaseProcessor):
    """
    A processor for reading a table of contents as a nested list of its entries.

    A block with a sound text layer takes its text and its indents from the
    layer. The recognition model reads any other block, and the image gives
    the indents.
    """

    block_types = (BlockTypes.TableOfContents,)
    contained_block_types: Annotated[
        list[BlockTypes],
        "Block types to remove if they're contained inside the contents.",
    ] = (BlockTypes.Text, BlockTypes.TextInlineMath)
    recognition_batch_size: Annotated[
        int,
        "The number of bands of a contents that the recognition model reads at once.",
        "Default is None, which will use the default batch size for the model.",
    ] = None
    pdftext_workers: Annotated[
        int,
        "The number of workers to use for pdftext.",
    ] = 1
    disable_tqdm: Annotated[
        bool,
        "Whether to disable the tqdm progress bar.",
    ] = False
    disable_ocr: Annotated[bool, "Disable OCR entirely."] = False
    # An entry is plain text: the depth stands in its place in the list.
    filter_tag_list = [*TableProcessor.filter_tag_list, "b"]

    def __init__(
        self,
        recognition_model: XiaomiRecognitionPredictor,
        detection_model: PPOCRDetectionPredictor,
        config=None,
    ):
        super().__init__(config)

        self.recognition_model = recognition_model
        self.detection_model = detection_model

    def __call__(self, document: Document):
        pages = [
            (page, blocks)
            for page in document.pages
            if (blocks := page.contained_blocks(document, self.block_types))
        ]
        reads = {}
        for page, blocks in self.layer_blocks(document):
            taken = set()
            for block, lines in blocks:
                if lines and not self.is_misread(page, lines):
                    reads[block.id] = self.read_layer(self.new_lines(lines, taken))
        if not self.disable_ocr:
            self.read_scans(document, pages, reads)

        numbers: NumberDepths = {}
        last_page_id = None
        for page, blocks in pages:
            # A contents that opens after a gap counts its sections anew.
            if last_page_id is not None and page.page_id > last_page_id + 1:
                numbers = {}
            last_page_id = page.page_id
            for block in blocks:
                if block.id in reads:
                    self.write_entries(block, reads[block.id], numbers)
            read = [block for block in blocks if block.entries]
            remove_covered_blocks(document, page, read, self.contained_block_types)

    def read_scans(
        self,
        document: Document,
        pages: list[tuple[PageGroup, list[TableOfContents]]],
        reads: dict,
    ) -> None:
        """Read the blocks without a sound layer into `reads`.

        A block that shares a part with a block before it waits for the read of
        that block, and then gives only the rows that the read does not hold.
        """
        pending = [
            ScanBlock(page, block, earlier)
            for page, blocks in pages
            for block, earlier in self.reading_order(blocks, reads)
        ]
        while pending:
            ready = [
                scan
                for scan in pending
                if all(other.id in reads for other in scan.earlier)
            ]
            self.read_blocks(document, ready, reads)
            pending = [scan for scan in pending if scan.block.id not in reads]

    @staticmethod
    def reading_order(
        blocks: list[TableOfContents], reads: dict
    ) -> list[tuple[TableOfContents, list[TableOfContents]]]:
        """The blocks to read, each with the overlapping blocks read before it.

        A block inside a larger one comes after it, because the larger block
        holds the entries in their order. Other blocks keep the page order.
        """
        by_size = sorted(blocks, key=lambda block: -block.polygon.area)
        order: list[TableOfContents] = [block for block in blocks if block.id in reads]

        def take(block: TableOfContents) -> None:
            if block in order:
                return
            for larger in by_size[: by_size.index(block)]:
                if block.polygon.intersection_pct(larger.polygon) >= _INSIDE:
                    take(larger)
            order.append(block)

        for block in blocks:
            take(block)
        return [
            (
                block,
                [
                    other
                    for other in order[:idx]
                    if block.polygon.intersection_area(other.polygon) > 0
                ],
            )
            for idx, block in enumerate(order)
            if block.id not in reads
        ]

    def read_blocks(
        self, document: Document, scans: list[ScanBlock], reads: dict
    ) -> None:
        for scan in scans:
            scan.image = scan.block.get_image(document, highres=True).convert("RGB")
        self.detection_model.disable_tqdm = self.disable_tqdm
        detected = self.detection_model(images=[scan.image for scan in scans])
        for scan, result in zip(scans, detected, strict=True):
            boxes = [line.bbox for line in result.bboxes]
            covers = [
                self.cover(scan, other)
                for other in scan.earlier
                if reads[other.id].entries
            ]
            scan.bands = self.bands(scan, boxes, covers)
        self.read_bands(scans)
        for scan in scans:
            reads[scan.block.id] = self.scan_entries(scan)

    @staticmethod
    def cover(scan: ScanBlock, other: TableOfContents) -> list[float]:
        """The frame of the other block in pixels of the image of this one."""
        size = scan.page.get_image(highres=True).size
        x, y = scan.block.polygon.rescale(scan.page.polygon.size, size).bbox[:2]
        x0, y0, x1, y1 = other.polygon.rescale(scan.page.polygon.size, size).bbox
        return [x0 - x, y0 - y, x1 - x, y1 - y]

    @staticmethod
    def bands(
        scan: ScanBlock, boxes: list[list[float]], covers: list[list[float]]
    ) -> list[ScanBand]:
        """The bands of the block to read, without the rows that are read already."""
        image = scan.image
        if not boxes and not has_ink(np.asarray(image)):
            return []
        if covers:
            own = [box for box in boxes if not any(is_inside(box, c) for c in covers)]
            block_box = [0, 0, *image.size]
            if not own and (boxes or any(is_inside(block_box, c) for c in covers)):
                return []
            scan.image = image = without_covered(image, boxes, own, covers)
            boxes = own
        scan.rows = level_edges(scan_rows(np.asarray(image), boxes))
        return text_bands(scan.rows, image.height)

    def read_bands(self, scans: list[ScanBlock]) -> None:
        """Read the bands, and the halves of each band with a cut or short read."""
        todo = [(scan, band) for scan in scans for band in scan.bands]
        self.recognition_model.disable_tqdm = self.disable_tqdm
        while todo:
            results = self.recognition_model(
                images=[scan.image for scan, _ in todo],
                polygons=[
                    [
                        [
                            [0, band.top],
                            [scan.image.width, band.top],
                            [scan.image.width, band.bottom],
                            [0, band.bottom],
                        ]
                    ]
                    for scan, band in todo
                ],
                recognition_batch_size=self.recognition_batch_size,
            )
            results = to_tag_stream(results, TEXT_TASK, self.filter_tag_list)
            for (_, band), result in zip(todo, results, strict=True):
                band.text = result.text_lines[0].text
                band.cut = result.text_lines[0].cut
                if band.cut or is_short(band):
                    band.parts = halve(band)
            todo = [(scan, part) for scan, band in todo for part in band.parts]

    @staticmethod
    def scan_entries(scan: ScanBlock) -> ReadContents:
        entries = []
        for band in (leaf for band in scan.bands for leaf in settled(band)):
            texts = [
                text for line in band.text.split("<br>") if (text := clean_entry(line))
            ]
            entries += zip(texts, entry_lefts(texts, band.rows), strict=True)
        tolerance = INDENT_TOLERANCE * row_height(scan.rows)
        return ReadContents(join_entries(entries), tolerance, tagged=True)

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
    def read_layer(lines: list[dict]) -> ReadContents:
        entries, tolerance = printed_entries(lines)
        return ReadContents([(entry.rows, entry.left) for entry in entries], tolerance)

    @staticmethod
    def write_entries(
        block: TableOfContents, contents: ReadContents, numbers: NumberDepths
    ) -> None:
        texts = [join_rows(rows) for rows, _ in contents.entries]
        lefts = [left for _, left in contents.entries]
        depths = entry_depths(
            list(zip(texts, lefts, strict=True)), contents.tolerance, numbers
        )
        to_html = escape_text if contents.tagged else plain_to_html
        block.structure = []
        block.entries = [
            ContentsEntry(html=to_html(text), depth=depth)
            for text, depth in zip(texts, depths, strict=True)
        ]


def plain_to_html(text: str) -> str:
    return escape(text, quote=False)


def escape_text(html: str) -> str:
    """The read with each sign outside its tags as text."""
    pieces = _TAG.split(html)
    pieces[::2] = [plain_to_html(piece) for piece in pieces[::2]]
    return "".join(pieces)


def is_inside(box: list[float], cover: list[float]) -> bool:
    """True when most of the box lies in the cover."""
    width = min(box[2], cover[2]) - max(box[0], cover[0])
    height = min(box[3], cover[3]) - max(box[1], cover[1])
    area = (box[2] - box[0]) * (box[3] - box[1])
    return width > 0 and height > 0 and 2 * width * height > area


def without_covered(
    image: Image.Image,
    boxes: list[list[float]],
    own: list[list[float]],
    covers: list[list[float]],
) -> Image.Image:
    """The image with the covered lines painted out, and each own line whole."""
    pixels = np.asarray(image)
    painted = pixels.copy()
    paper = np.median(pixels, axis=(0, 1))

    def part(box: list[float]) -> tuple[slice, slice]:
        x0, y0, x1, y1 = (max(int(edge), 0) for edge in box)
        return slice(y0, y1), slice(x0, x1)

    for box in [*covers, *(box for box in boxes if box not in own)]:
        painted[part(box)] = paper
    for box in own:
        painted[part(box)] = pixels[part(box)]
    return Image.fromarray(painted)


def join_rows(rows: list[str]) -> str:
    """The printed rows of one entry as one line of text."""
    text, *tails = [fix_text_keep_width(row) for row in rows]
    for tail in tails:
        if joins_without_space(text, tail):
            text += tail
        else:
            text = TableProcessor.join_wrapped(text, tail)
    return text
