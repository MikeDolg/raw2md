import copy
import re
import unicodedata
from collections import Counter
from typing import Annotated

import regex
from ftfy import fix_text
from PIL import Image

from raw2md_engine.marker.builders import BaseBuilder
from raw2md_engine.marker.builders.layer_ink import LayerInk
from raw2md_engine.marker.providers.pdf import PdfProvider
from raw2md_engine.marker.schema import BlockTypes
from raw2md_engine.marker.schema.blocks import BlockId
from raw2md_engine.marker.schema.blocks.base import Block
from raw2md_engine.marker.schema.document import Document
from raw2md_engine.marker.schema.groups import PageGroup
from raw2md_engine.marker.schema.groups.page import PICTURE_BLOCK_TYPES
from raw2md_engine.marker.schema.polygon import PolygonBox
from raw2md_engine.marker.schema.registry import get_block_class
from raw2md_engine.marker.schema.text.char import Char
from raw2md_engine.marker.schema.text.line import Line
from raw2md_engine.marker.schema.text.span import Span
from raw2md_engine.marker.util import (
    fix_text_keep_width,
    get_closing_tag_type,
    get_opening_tag_type,
)
from raw2md_engine.surya.recognition.schema import OCRResult, TextChar, TextLine
from raw2md_engine.surya.recognition.xiaomi import (
    TEXT_TASK,
    XiaomiRecognitionPredictor,
    to_tag_stream,
)

LAYER_BAD_MARKS = ("^", chr(0xFFFD))
REREAD_EXCLUDED_BLOCKS = (
    BlockTypes.Picture,
    BlockTypes.Figure,
    BlockTypes.Table,
    BlockTypes.Form,
    BlockTypes.TableOfContents,
)
REREAD_TOKEN_STEPS = (64, 128, 256, 512)
_MATH_SPAN = re.compile(r"<math[^>]*>.*?</math>", re.DOTALL)
_REPEATED_GROUP = re.compile(r"(.{3,}?)\1{4,}", re.DOTALL)

FORMULA_MARKS = ("^", "_", "\\", chr(0xB0), chr(0xFFFD))
# A lone letter below this share of the lines of a document is not a word of
# its language, so it is likely the name of a quantity.
RARE_LETTER_SHARE = 0.02
_FILLED_MATH = re.compile(r"<math[^>]*>\s*(?!</math>)\S")
_WORD_EDGES = regex.compile(r"^\W+|\W+$")
_QUOTES = "\"'" + "".join(
    map(chr, (0xAB, 0xBB, 0x2018, 0x2019, 0x201C, 0x201D, 0x201E))
)
_WORD_BREAK = re.compile(rf"[\s()\[\]{_QUOTES}]+|(?<!\d)[.,:;]|[.,:;](?!\d)")
# The glyphs that a printed rule at the side of a cell reads as.
RULE_GLYPHS = "|" + chr(0x2502) + chr(0x00A6) + chr(0xFF5C)
# Only a letter with case counts below. A script without case can write words
# with no space and signs between them, and each of its lines would match.
_CASED = r"[\p{Lu}\p{Ll}\p{Lt}]"
_CASED_LETTER = regex.compile(_CASED)
_CASE_JUMP = regex.compile(r"\p{Ll}\p{Lu}")
_INDEXED_NAME = regex.compile(rf"^{_CASED}{{1,3}}\d")
# Hyphens, dashes, quotes, and the signs of prose may stand inside a word.
_SIGN_IN_WORD = regex.compile(
    _CASED + r"[^\w\s\-\u2013\u2014'\u2019.,/():;\u00AD&]+[^\W_]"
)


def has_layer_mark(text: str) -> bool:
    """A scan page marks an unread glyph in its text layer with `^` or U+FFFD."""
    return any(mark in text for mark in LAYER_BAD_MARKS)


def lone_letters(text: str) -> set[str]:
    words = (_WORD_EDGES.sub("", word) for word in text.split())
    return {word.lower() for word in words if _CASED_LETTER.fullmatch(word)}


def common_letters(lines: list[str]) -> set[str]:
    """The letters that stand alone often enough to be words of the document."""
    counts = Counter(letter for line in lines for letter in lone_letters(line))
    return {
        letter
        for letter, count in counts.items()
        if count >= RARE_LETTER_SHARE * len(lines)
    }


def has_formula_sign(text: str, common: set[str]) -> bool:
    """Whether a layer line looks like a formula that an OCR program misread.

    `common` holds the letters that stand alone as words of the document.
    """
    if any(
        char in FORMULA_MARKS or unicodedata.category(char) == "Sm" for char in text
    ):
        return True
    if lone_letters(text) - common:
        return True
    return any(_is_formula_word(word) for word in text.split())


def _is_formula_word(word: str) -> bool:
    scripts = {
        unicodedata.name(letter, "").split(" ")[0]
        for letter in _CASED_LETTER.findall(word)
    }
    bare = _WORD_EDGES.sub("", word)
    return (
        len(scripts) > 1
        or _CASE_JUMP.search(bare) is not None
        or _INDEXED_NAME.search(bare) is not None
        or _SIGN_IN_WORD.search(word) is not None
    )


def bbox_center_in_blocks(
    line_bbox: list[float], block_bboxes: list[list[float]]
) -> bool:
    center_x = (line_bbox[0] + line_bbox[2]) / 2
    center_y = (line_bbox[1] + line_bbox[3]) / 2
    return any(
        bbox[0] <= center_x <= bbox[2] and bbox[1] <= center_y <= bbox[3]
        for bbox in block_bboxes
    )


def reread_token_limit(layer_text: str) -> int:
    """The token budget for a line, rounded up to a step; 512 is the ceiling."""
    wanted = 3 * len(layer_text) + 48
    for step in REREAD_TOKEN_STEPS:
        if wanted <= step:
            return step
    return REREAD_TOKEN_STEPS[-1]


def accept_reread(text: str) -> bool:
    """A re-read replaces the layer line only when it is clean."""
    if not fix_text(text).strip():
        return False
    if _REPEATED_GROUP.search(text):
        return False
    math_spans = _MATH_SPAN.findall(text)
    if any("{}" in span for span in math_spans):
        return False
    outside_math = _MATH_SPAN.sub("", text)
    return not has_layer_mark(outside_math)


def accept_block_reading(reading: TextLine) -> bool:
    """A block reading replaces the layer only when it is whole and holds text.

    A rule or an icon can read as signs alone, and such a line is no text.
    """
    return (
        not reading.cut
        and any(char.text.isalnum() for char in reading.chars)
        and accept_reread(reading.text)
    )


def accept_font_reading(reading: TextLine, layer_text: str) -> bool:
    """A reading of a line or cell with a misread font may be a symbol alone.

    The layer prints a character there, so a symbol is no icon. One symbol
    stands for one glyph, or it would drop the rest of the layer text. A bar
    is a rule of a table grid.
    """
    chars = [c.text for c in reading.chars if c.bbox_valid and c.text.strip()]
    return (
        not reading.cut
        and (
            any(char.isalnum() for char in chars)
            or (
                len(layer_text.strip()) == 1
                and len(chars) == 1
                and chars[0] not in RULE_GLYPHS
                and unicodedata.category(chars[0])[0] == "S"
            )
        )
        and accept_reread(reading.text)
    )


def _words(reading: TextLine) -> str:
    """The words of a reading between spaces, without case and punctuation.

    A mark between two digits stays, so `12.5` is not `125`.
    """
    text = "".join(
        char.text if char.bbox_valid else " " if char.text == "<br>" else ""
        for char in reading.chars
    )
    words = _WORD_BREAK.split(text.casefold())
    return f" {' '.join(filter(None, words))} "


def accept_formula_reading(reading: TextLine) -> bool:
    """A reading of a formula block or cell needs a formula as well.

    Without a formula the layer is the better text of the two.
    """
    return _FILLED_MATH.search(reading.text) is not None and accept_block_reading(
        reading
    )


class OcrBuilder(BaseBuilder):
    """
    A builder for performing OCR on PDF pages and merging the results into the document.
    """

    recognition_batch_size: Annotated[
        int,
        "The number of crops that the recognition model reads at once.",
        "Default is None, which will use the default batch size for the model.",
    ] = None
    disable_tqdm: Annotated[
        bool,
        "Disable tqdm progress bars.",
    ] = False
    # We can skip tables here, since the TableProcessor will re-OCR
    skip_ocr_blocks: Annotated[
        list[BlockTypes],
        "Blocktypes to skip OCRing by the model in this stage."
        "By default, this avoids recognizing lines inside equations/tables (handled later), figures, and pictures",
        "Note that we **do not** have to skip group types, since they are not built by this point",
    ] = [
        BlockTypes.Equation,
        BlockTypes.Figure,
        BlockTypes.Picture,
        BlockTypes.Table,
        BlockTypes.Form,
        BlockTypes.TableOfContents,
    ]
    reread_skip_blocks: Annotated[
        list[BlockTypes],
        "Blocktypes that the re-read of blocks on a layer page skips,",
        "in addition to skip_ocr_blocks. The output does not hold them.",
    ] = [BlockTypes.PageHeader, BlockTypes.PageFooter]
    keep_chars: Annotated[bool, "Keep individual characters."] = False
    block_mode_intersection_thresh: Annotated[
        float, "Max intersection before falling back to line mode"
    ] = 0.5

    def __init__(self, recognition_model: XiaomiRecognitionPredictor, config=None):
        super().__init__(config)

        self.recognition_model = recognition_model

    def __call__(self, document: Document, provider: PdfProvider):
        pages_to_ocr = [
            page for page in document.pages if page.text_extraction_method == "surya"
        ]
        ocr_page_images, block_polygons, block_ids = self.get_ocr_images_polygons_ids(
            document, pages_to_ocr, provider
        )
        self.ocr_extraction(
            document, pages_to_ocr, ocr_page_images, block_polygons, block_ids
        )
        # The blocks go first: a refused block still gets its marked lines read.
        self.reread_blocks(document, provider)
        self.reread_layer_lines(document, provider)

    def layer_pages(self, document: Document) -> list[PageGroup]:
        return [
            page for page in document.pages if page.text_extraction_method == "pdftext"
        ]

    def layer_scan_pages(
        self, document: Document, provider: PdfProvider
    ) -> list[PageGroup]:
        return [
            page
            for page in self.layer_pages(document)
            if page.page_id in provider.scan_pages
        ]

    def reread_block_candidates(
        self, document: Document, page: PageGroup
    ) -> list[Block]:
        return [
            block
            for block in page.structure_blocks(document)
            if block.block_type not in self.skip_ocr_blocks
            and block.block_type not in self.reread_skip_blocks
        ]

    def left_out_blocks(
        self, document: Document, page: PageGroup, provider: PdfProvider
    ) -> list[Block]:
        """The blocks whose visible text the layer of the page does not hold.

        An overlap with a block of the layer does not matter: the ink of that
        block is covered, so most of the ink here is text that is missing.
        """
        ink = LayerInk(
            page.get_image(highres=False), provider.get_page_bbox(page.page_id).size
        )
        for provider_line in provider.page_lines.get(page.page_id, []):
            for span in provider_line.spans:
                if span.text.strip():
                    ink.cover(span.polygon.bbox)
        return [
            block
            for block in self.reread_block_candidates(document, page)
            if ink.is_left_out(block.polygon.bbox)
        ]

    def repeats_neighbor(
        self, block: Block, reading: TextLine, kept: list[tuple[Block, TextLine]]
    ) -> bool:
        """Whether a block around this one already gave the text of the reading.

        The layout can put two frames around one text. Frames that overlap can
        also hold different lines, so the readings decide and not the frames.
        """
        text = _words(reading)
        return any(
            text in _words(other_reading) and self.overlaps(block, other)
            for other, other_reading in kept
        )

    def formula_blocks(
        self, document: Document, page: PageGroup, common: set[str]
    ) -> list[Block]:
        return [
            block
            for block in self.reread_block_candidates(document, page)
            if any(
                has_formula_sign(self.layer_line_text(document, line), common)
                for line in block.contained_blocks(document, [BlockTypes.Line])
            )
            and not self.crop_takes_neighbor(document, page, block)
        ]

    def crop_takes_neighbor(
        self, document: Document, page: PageGroup, block: Block
    ) -> bool:
        """Whether the crop of the block would take in the text of another block.

        The share is of the smaller block, so a small block inside a large one
        counts for both. Blocks that overlap elsewhere on the page do not count.
        """
        return any(
            self.overlaps(block, other)
            for other in page.structure_blocks(document)
            if other.id != block.id
        )

    def overlaps(self, block: Block, other: Block) -> bool:
        return block.polygon.intersection_area(
            other.polygon
        ) > self.block_mode_intersection_thresh * min(
            block.polygon.area, other.polygon.area
        )

    def reread_blocks(self, document: Document, provider: PdfProvider):
        """Read whole the blocks that the layer of a page leaves out or misreads.

        A block whose text the layer leaves out takes any clean reading. On a
        scan page a layer line can look like a formula: a text layer holds no
        formulas, so an outside OCR program leaves them as garbage. Such a
        block takes only a reading with a formula.
        """
        scan_pages = self.layer_scan_pages(document, provider)
        if scan_pages:
            common = common_letters(
                [
                    "".join(span.text for span in provider_line.spans)
                    for page_lines in provider.page_lines.values()
                    for provider_line in page_lines
                ]
            )
            # The table processor reads the formula cells of these pages later.
            for page in scan_pages:
                page.common_letters = common

        page_blocks = []
        left_out_ids = set()
        for page in self.layer_pages(document):
            blocks = self.left_out_blocks(document, page, provider)
            left_out_ids.update(block.id for block in blocks)
            if page.common_letters is not None:
                blocks += [
                    block
                    for block in self.formula_blocks(
                        document, page, page.common_letters
                    )
                    if block.id not in left_out_ids
                ]
            if blocks:
                page_blocks.append((page, blocks))
        if not page_blocks:
            return

        images = [page.get_image(highres=True) for page, _ in page_blocks]
        self.recognition_model.disable_tqdm = self.disable_tqdm
        results: list[OCRResult] = to_tag_stream(
            self.recognition_model(
                images=images,
                polygons=[
                    [
                        self.layer_line_polygon(block, provider, page, image)
                        for block in blocks
                    ]
                    for (page, blocks), image in zip(page_blocks, images, strict=True)
                ],
                recognition_batch_size=self.recognition_batch_size,
            ),
            TEXT_TASK,
        )
        for (page, blocks), image, result in zip(
            page_blocks, images, results, strict=True
        ):
            kept: list[tuple[Block, TextLine]] = []
            # The largest block goes first, so a repeat inside it is dropped.
            for block, reading in sorted(
                zip(blocks, result.text_lines, strict=True),
                key=lambda pair: pair[0].polygon.area,
                reverse=True,
            ):
                if block.id not in left_out_ids:
                    if not accept_formula_reading(reading):
                        continue
                elif not accept_block_reading(reading) or self.repeats_neighbor(
                    block, reading, kept
                ):
                    continue
                else:
                    kept.append((block, reading))
                self.replace_block_lines(document, page, block, reading, image)
                block.text_extraction_method = "surya"

    def layer_reread_candidates(
        self, document: Document, page: PageGroup
    ) -> list[Line]:
        """The marked lines of a page whose text the output takes from the layer.

        A picture frame can cover a text block, so a picture leaves out its own
        lines only, not each line with its center in the frame.
        """
        blocks = page.structure_blocks(document)
        excluded = [
            block.polygon.bbox
            for block in blocks
            if block.block_type in REREAD_EXCLUDED_BLOCKS
            and block.block_type not in PICTURE_BLOCK_TYPES
        ]
        in_pictures = {
            line.id
            for block in blocks
            if block.block_type in PICTURE_BLOCK_TYPES
            for line in block.contained_blocks(document, [BlockTypes.Line])
        }
        return [
            line
            for line in page.contained_blocks(document, [BlockTypes.Line])
            # A line of an accepted block may hold `^` inside its formula.
            if line.text_extraction_method != "surya"
            and line.id not in in_pictures
            and has_layer_mark(self.layer_line_text(document, line))
            and not bbox_center_in_blocks(line.polygon.bbox, excluded)
        ]

    def misread_font_lines(self, document: Document, page: PageGroup) -> list[Line]:
        """The lines with a character of a font that the layer gives wrong.

        A line of a block that the model already read is not a layer line.
        """
        if not page.misread_fonts:
            return []
        return [
            line
            for block in self.reread_block_candidates(document, page)
            for line in block.contained_blocks(document, [BlockTypes.Line])
            if line.text_extraction_method != "surya"
            and any(
                span.font in page.misread_fonts and span.text.strip()
                for span in self.layer_spans(document, line)
            )
        ]

    def layer_spans(self, document: Document, line: Line) -> list[Span]:
        blocks = [document.get_block(block_id) for block_id in line.structure or []]
        return [block for block in blocks if isinstance(block, Span)]

    def layer_line_text(self, document: Document, line: Line) -> str:
        # With keep_chars a span holds Char children that carry no text,
        # so the span text is read directly.
        return "".join(span.text for span in self.layer_spans(document, line))

    def reread_layer_lines(self, document: Document, provider: PdfProvider):
        """Re-read single layer lines, one polygon per line.

        A scan page gives its marked lines. Any other page gives the lines with
        a font whose letters are wrong: the other fonts of the page are right.
        The model runs once per token limit, on every page that holds a line
        of that limit. A clean reading replaces the spans of its line.
        """
        groups: dict[int, dict[int, list[Line]]] = {}
        for page in self.layer_pages(document):
            candidates = (
                self.layer_reread_candidates
                if page.page_id in provider.scan_pages
                else self.misread_font_lines
            )
            for line in candidates(document, page):
                limit = reread_token_limit(self.layer_line_text(document, line).strip())
                groups.setdefault(limit, {}).setdefault(page.page_id, []).append(line)

        self.recognition_model.disable_tqdm = self.disable_tqdm
        for max_tokens in sorted(groups):
            page_lines = groups[max_tokens]
            pages = [document.get_page(page_id) for page_id in page_lines]
            images = [page.get_image(highres=True) for page in pages]
            polygons = [
                [
                    self.layer_line_polygon(line, provider, page, image)
                    for line in page_lines[page.page_id]
                ]
                for page, image in zip(pages, images, strict=True)
            ]
            results: list[OCRResult] = to_tag_stream(
                self.recognition_model(
                    images=images,
                    polygons=polygons,
                    recognition_batch_size=self.recognition_batch_size,
                    max_tokens=max_tokens,
                ),
                TEXT_TASK,
            )
            for page, image, page_result in zip(pages, images, results, strict=True):
                for line, line_result in zip(
                    page_lines[page.page_id], page_result.text_lines, strict=True
                ):
                    # A cut reading would drop the end of the line.
                    if line_result.cut:
                        continue
                    # The layer of a scan page is garbage at the mark. Here the
                    # rest of the line is right, so a poor reading is a loss.
                    if page.misread_fonts and not accept_font_reading(
                        line_result, self.layer_line_text(document, line)
                    ):
                        continue
                    self.replace_layer_line(document, page, line, line_result, image)

    def layer_line_polygon(
        self, block: Block, provider: PdfProvider, page: PageGroup, image: Image.Image
    ) -> list[list[int]]:
        page_size = provider.get_page_bbox(page.page_id).size
        polygon = (
            copy.deepcopy(block.polygon)
            .rescale(page_size, image.size)
            .fit_to_bounds((0, 0, *image.size))
        )
        return [[int(x) for x in point] for point in polygon.polygon]

    def replace_layer_line(
        self,
        document: Document,
        page: PageGroup,
        line: Line,
        line_result: TextLine,
        image: Image.Image,
    ):
        if not accept_reread(line_result.text):
            return
        spans = [
            span
            for line_spans in self.spans_from_html_chars(line_result.chars, page, image)
            for span in line_spans
        ]
        # A reading of format tags alone, or of blanks inside them, leaves
        # no text; the layer line stays.
        if not any(span.text.strip() for span in spans):
            return
        self.replace_line_spans(document, page, line, spans)
        line.text_extraction_method = "surya"

    def select_ocr_blocks_by_mode(
        self, block: Block, block_lines: list[Block], page_max_intersection_pct: float
    ):
        # The model reads each block whole. On a page whose blocks overlap, a
        # block crop would take in the text of its neighbour, so the detected
        # lines are read one by one instead.
        if page_max_intersection_pct > self.block_mode_intersection_thresh:
            return block_lines
        return [block]

    def get_ocr_images_polygons_ids(
        self, document: Document, pages: list[PageGroup], provider: PdfProvider
    ):
        highres_images, highres_polys, block_ids = [], [], []
        for document_page in pages:
            page_highres_image = document_page.get_image(highres=True)
            page_highres_polys = []
            page_block_ids = []

            page_size = provider.get_page_bbox(document_page.page_id).size
            image_size = page_highres_image.size
            max_intersection_pct = (
                document_page.compute_max_structure_block_intersection_pct()
            )
            for block in document_page.structure_blocks(document):
                if block.block_type in self.skip_ocr_blocks:
                    # Skip OCR
                    continue

                block_lines = block.contained_blocks(document, [BlockTypes.Line])
                blocks_to_ocr = self.select_ocr_blocks_by_mode(
                    block, block_lines, max_intersection_pct
                )

                block.text_extraction_method = "surya"
                for block in blocks_to_ocr:
                    # Fit the polygon to image bounds since PIL image crop expands by default which might create bad images for the OCR model.
                    block_polygon_rescaled = (
                        copy.deepcopy(block.polygon)
                        .rescale(page_size, image_size)
                        .fit_to_bounds((0, 0, *image_size))
                    )
                    block_bbox_rescaled = block_polygon_rescaled.polygon
                    block_bbox_rescaled = [
                        [int(x) for x in point] for point in block_bbox_rescaled
                    ]

                    page_highres_polys.append(block_bbox_rescaled)
                    page_block_ids.append(block.id)

            highres_images.append(page_highres_image)
            highres_polys.append(page_highres_polys)
            block_ids.append(page_block_ids)

        return highres_images, highres_polys, block_ids

    def ocr_extraction(
        self,
        document: Document,
        pages: list[PageGroup],
        images: list[any],
        block_polygons: list[list[list[list[int]]]],  # polygons
        block_ids: list[list[BlockId]],
    ):
        if sum(len(b) for b in block_polygons) == 0:
            return

        self.recognition_model.disable_tqdm = self.disable_tqdm
        recognition_results: list[OCRResult] = to_tag_stream(
            self.recognition_model(
                images=images,
                polygons=block_polygons,
                recognition_batch_size=self.recognition_batch_size,
            ),
            TEXT_TASK,
        )

        assert (
            len(recognition_results) == len(images) == len(pages) == len(block_ids)
        ), (
            f"Mismatch in OCR lengths: {len(recognition_results)}, {len(images)}, {len(pages)}, {len(block_ids)}"
        )
        for document_page, page_recognition_result, page_block_ids, image in zip(
            pages, recognition_results, block_ids, images
        ):
            for block_id, block_ocr_result in zip(
                page_block_ids, page_recognition_result.text_lines
            ):
                if not fix_text(block_ocr_result.text):
                    continue

                block = document_page.get_block(block_id)
                if block.block_type == BlockTypes.Line:
                    all_line_spans = self.spans_from_html_chars(
                        block_ocr_result.chars, document_page, image
                    )
                    # flatten all spans across lines
                    flat_spans = [
                        s for line_spans in all_line_spans for s in line_spans
                    ]
                    self.replace_line_spans(document, document_page, block, flat_spans)
                else:
                    self.replace_block_lines(
                        document, document_page, block, block_ocr_result, image
                    )

    def replace_block_lines(
        self,
        document: Document,
        page: PageGroup,
        block: Block,
        reading: TextLine,
        image: Image.Image,
    ):
        # This is a nested list of spans, so multiple lines are supported
        all_line_spans = self.spans_from_html_chars(reading.chars, page, image)
        refs = {
            span.text.strip(): span.url
            for span in block.contained_blocks(page, block_types=[BlockTypes.Span])
            if span.url and span.text.strip()
        }
        # Clear out any old lines. Mark as removed for the json ocr renderer
        detected_lines = block.contained_blocks(page, block_types=[BlockTypes.Line])
        if detected_lines:
            block.detected_line_polygons = [
                copy.deepcopy(line.polygon) for line in detected_lines
            ]
        for line in detected_lines:
            line.removed = True
        block.structure = []

        for line_spans in all_line_spans:
            # TODO Replace this polygon with the polygon for each line, constructed from the spans
            # This needs the OCR model bbox predictions to improve first
            new_line = Line(
                polygon=block.polygon,
                page_id=block.page_id,
                text_extraction_method="surya",
            )
            page.add_full_block(new_line)
            block.add_structure(new_line)
            self.replace_line_spans(document, page, new_line, line_spans, refs)

    # TODO Fix polygons when we cut the span into multiple spans
    def link_and_break_span(self, span: Span, text: str, match_text, url: str):
        before_text, _, after_text = text.partition(match_text)
        before_span, after_span = None, None
        if before_text:
            before_span = copy.deepcopy(span)
            before_span.structure = []  # Avoid duplicate characters
            before_span.text = before_text
        if after_text:
            after_span = copy.deepcopy(span)
            after_span.text = after_text
            after_span.structure = []  # Avoid duplicate characters

        match_span = copy.deepcopy(span)
        match_span.text = match_text
        match_span.url = url

        return before_span, match_span, after_span

    # Pull all refs from old spans and attempt to insert back into appropriate place in new spans
    def replace_line_spans(
        self,
        document: Document,
        page: PageGroup,
        line: Line,
        new_spans: list[Span],
        refs: dict[str, str] | None = None,
    ):
        # Refs of the caller lose each match, so the next line cannot repeat it
        text_ref_matching = refs
        if text_ref_matching is None:
            old_spans = line.contained_blocks(document, [BlockTypes.Span])
            text_ref_matching = {span.text: span.url for span in old_spans if span.url}

        # Insert refs into new spans, since the OCR model does not (cannot) generate these
        final_new_spans = []
        for span in new_spans:
            # Use for copying attributes into new spans
            original_span = copy.deepcopy(span)
            remaining_text = span.text
            while remaining_text:
                matched = False
                for match_text, url in text_ref_matching.items():
                    # A label inside a formula is a part of it, not the link,
                    # so a formula links only as a whole and is never cut.
                    if "math" not in original_span.formats:
                        part = match_text
                    elif match_text.strip() == remaining_text.strip():
                        part = remaining_text
                    else:
                        continue
                    if part in remaining_text:
                        matched = True
                        before, current, after = self.link_and_break_span(
                            original_span, remaining_text, part, url
                        )
                        if before:
                            final_new_spans.append(before)
                        final_new_spans.append(current)
                        if after:
                            remaining_text = after.text
                        else:
                            remaining_text = ""  # No more text left
                        # Prevent repeat matches
                        del text_ref_matching[match_text]
                        break
                if not matched:
                    remaining_span = copy.deepcopy(original_span)
                    remaining_span.text = remaining_text
                    final_new_spans.append(remaining_span)
                    break

        # Clear the old spans from the line
        line.structure = []
        for span in final_new_spans:
            page.add_full_block(span)
            line.structure.append(span.id)

    def assign_chars(self, span: Span, current_chars: list[Char]):
        if self.keep_chars:
            span.structure = [c.id for c in current_chars]

        return []

    def store_char(self, char: Char, current_chars: list[Char], page: PageGroup):
        if self.keep_chars:
            current_chars.append(char)
            page.add_full_block(char)

    def spans_from_html_chars(
        self, chars: list[TextChar], page: PageGroup, image: Image.Image
    ) -> list[list[Span]]:
        # Turn input characters from surya into spans - also store the raw characters
        SpanClass: Span = get_block_class(BlockTypes.Span)
        CharClass: Char = get_block_class(BlockTypes.Char)

        all_line_spans = []
        current_line_spans = []
        formats = {"plain"}
        current_span = None
        current_chars = []
        image_size = image.size

        for idx, char in enumerate(chars):
            char_box = PolygonBox(polygon=char.polygon).rescale(
                image_size, page.polygon.size
            )
            marker_char = CharClass(
                text=char.text,
                idx=idx,
                page_id=page.page_id,
                polygon=char_box,
            )

            if char.text == "<br>":
                if current_span:
                    current_chars = self.assign_chars(current_span, current_chars)
                    current_line_spans.append(current_span)
                    current_span = None
                if current_line_spans:
                    current_line_spans[-1].text += "\n"
                    all_line_spans.append(current_line_spans)
                    current_line_spans = []
                continue

            is_opening_tag, format = get_opening_tag_type(char.text)
            if is_opening_tag and format not in formats:
                formats.add(format)
                if current_span:
                    current_chars = self.assign_chars(current_span, current_chars)
                    current_line_spans.append(current_span)
                    current_span = None

                if format == "math":
                    current_span = SpanClass(
                        text="",
                        formats=list(formats),
                        page_id=page.page_id,
                        polygon=char_box,
                        minimum_position=0,
                        maximum_position=0,
                        font="Unknown",
                        font_weight=0,
                        font_size=0,
                    )
                    self.store_char(marker_char, current_chars, page)
                continue

            is_closing_tag, format = get_closing_tag_type(char.text)
            if is_closing_tag:
                # Useful since the OCR model sometimes returns closing tags without an opening tag
                try:
                    formats.remove(format)
                except Exception:
                    continue
                if current_span:
                    current_chars = self.assign_chars(current_span, current_chars)
                    current_line_spans.append(current_span)
                    current_span = None
                continue

            if not current_span:
                current_span = SpanClass(
                    text=fix_text_keep_width(char.text, math="math" in formats),
                    formats=list(formats),
                    page_id=page.page_id,
                    polygon=char_box,
                    minimum_position=0,
                    maximum_position=0,
                    font="Unknown",
                    font_weight=0,
                    font_size=0,
                )
                self.store_char(marker_char, current_chars, page)
                continue

            current_span.text = fix_text_keep_width(
                current_span.text + char.text, math="math" in formats
            )
            self.store_char(marker_char, current_chars, page)

            # Tokens inside a math span don't have valid boxes, so we skip the merging
            if "math" not in formats:
                current_span.polygon = current_span.polygon.merge([char_box])

        # Add the last span to the list
        if current_span:
            self.assign_chars(current_span, current_chars)
            current_line_spans.append(current_span)

        # flush last line
        if current_line_spans:
            current_line_spans[-1].text += "\n"
            all_line_spans.append(current_line_spans)

        return all_line_spans
