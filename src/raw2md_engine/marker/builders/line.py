from collections import defaultdict
from copy import deepcopy
from functools import partial
from typing import Annotated

import numpy as np
from PIL import Image

from raw2md_engine.marker.builders import BaseBuilder
from raw2md_engine.marker.builders.layer_fonts import (
    LayerLine,
    broken_pages,
    fonts_in_tables,
    fonts_of_output,
    is_misrecognized,
    misread_fonts,
    mixed_lines,
    scan_page_lines,
    score_fonts,
    score_lines,
    unused_boxes,
    usable_lines,
)
from raw2md_engine.marker.builders.ocr import bbox_center_in_blocks, reread_token_limit
from raw2md_engine.marker.providers import ProviderOutput, ProviderPageLines
from raw2md_engine.marker.providers.pdf import PdfProvider
from raw2md_engine.marker.schema import BlockTypes
from raw2md_engine.marker.schema.document import Document
from raw2md_engine.marker.schema.groups.page import PageGroup
from raw2md_engine.marker.schema.polygon import PolygonBox
from raw2md_engine.marker.schema.registry import get_block_class
from raw2md_engine.marker.schema.text.line import Line
from raw2md_engine.marker.util import matrix_intersection_area
from raw2md_engine.marker.utils.image import is_blank_image
from raw2md_engine.surya.detection.ppocr import PPOCRDetectionPredictor
from raw2md_engine.surya.recognition.xiaomi import XiaomiRecognitionPredictor

# Boxes are in one row when their middles differ by less than this share of
# the median box height.
ROW_MIDDLE = 0.4


def sort_rows(boxes: list[PolygonBox]) -> list[PolygonBox]:
    """The detector boxes row by row from the top, each row from the left.

    The tops of the boxes of one row differ, so the tops give no row order. A
    box below every box of a row starts a row of its own: small print stands
    closer than the median box height tells.
    """
    if not boxes:
        return []
    near = ROW_MIDDLE * float(np.median([box.height for box in boxes]))
    rows: list[list[PolygonBox]] = []
    for box in sorted(boxes, key=lambda box: box.center[1]):
        if (
            rows
            and box.center[1] - np.mean([b.center[1] for b in rows[-1]]) < near
            and box.y_start < max(b.y_end for b in rows[-1])
        ):
            rows[-1].append(box)
        else:
            rows.append([box])
    return [box for row in rows for box in sorted(row, key=lambda box: box.x_start)]


class LineBuilder(BaseBuilder):
    """
    A builder for detecting text lines. Merges the detected lines with the lines from the provider
    """

    recognition_batch_size: Annotated[
        int,
        "The number of layer lines that the recognition model reads at once.",
        "Default is None, which will use the default batch size for the model.",
    ] = None
    layout_coverage_min_lines: Annotated[
        int,
        "The minimum number of PdfProvider lines that must be covered by the layout model",
        "to consider the lines from the PdfProvider valid.",
    ] = 1
    layout_coverage_threshold: Annotated[
        float,
        "The minimum coverage ratio required for the layout model to consider",
        "the lines from the PdfProvider valid.",
    ] = 0.25
    min_document_ocr_threshold: Annotated[
        float,
        "If less pages than this threshold are good, OCR will happen in the document.  Otherwise it will not.",
    ] = 0.85
    provider_line_provider_line_min_overlap_pct: Annotated[
        float,
        "The shared area of two trimmed provider lines, in square points,",
        "above which they overlap.",
    ] = 0.1
    provider_line_trim: Annotated[
        float,
        "The share of its height that a provider line loses at the top and at the",
        "bottom before the overlap check. A sideways line loses the share of its",
        "width at its two sides too. A line of a scan page loses nothing.",
    ] = 0.13
    excluded_for_coverage: Annotated[
        tuple[BlockTypes],
        "A list of block types to exclude from the layout coverage check.",
    ] = (
        BlockTypes.Figure,
        BlockTypes.Picture,
        BlockTypes.Table,
        BlockTypes.FigureGroup,
        BlockTypes.TableGroup,
        BlockTypes.PictureGroup,
    )
    ocr_remove_blocks: tuple[BlockTypes, ...] = (
        BlockTypes.Table,
        BlockTypes.Form,
        BlockTypes.TableOfContents,
    )
    disable_tqdm: Annotated[
        bool,
        "Disable tqdm progress bars.",
    ] = False
    disable_ocr: Annotated[
        bool,
        "Disable OCR for the document. This will only use the lines from the provider.",
    ] = False
    keep_chars: Annotated[bool, "Keep individual characters."] = False

    def __init__(
        self,
        detection_model: PPOCRDetectionPredictor,
        recognition_model: XiaomiRecognitionPredictor,
        config=None,
    ):
        super().__init__(config)

        self.detection_model = detection_model
        self.recognition_model = recognition_model

    def __call__(self, document: Document, provider: PdfProvider):
        # Disable inline detection for documents where layout model doesn't detect any equations
        # Also disable if we won't use the inline detections (if we aren't using the LLM)
        provider_lines, ocr_lines = self.get_all_lines(document, provider)
        self.merge_blocks(document, provider_lines, ocr_lines)

    def get_detection_results(
        self, page_images: list[Image.Image], run_detection: list[bool]
    ):
        self.detection_model.disable_tqdm = self.disable_tqdm
        page_detection_results = self.detection_model(
            images=page_images, join_rows=True
        )

        assert len(page_detection_results) == sum(run_detection)
        detection_results = []
        idx = 0
        for good in run_detection:
            if good:
                detection_results.append(page_detection_results[idx])
                idx += 1
            else:
                detection_results.append(None)
        assert idx == len(page_images)

        assert len(run_detection) == len(detection_results)
        return detection_results

    def get_all_lines(self, document: Document, provider: PdfProvider):
        # Without OCR the layer stays whatever its fonts hold.
        broken_layers, judged_fonts = (
            (set(), set())
            if self.disable_ocr
            else self.broken_layer_pages(document, provider)
        )

        boxes_to_ocr = {page.page_id: [] for page in document.pages}
        page_lines = {page.page_id: [] for page in document.pages}

        LineClass: Line = get_block_class(BlockTypes.Line)

        layout_good = []
        for document_page in document.pages:
            provider_lines: list[ProviderOutput] = provider.page_lines.get(
                document_page.page_id, []
            )
            provider_lines_good = all(
                [
                    bool(provider_lines),
                    document_page.page_id not in broken_layers,
                    self.check_layout_coverage(document_page, provider_lines),
                    self.check_line_overlaps(
                        document_page,
                        provider_lines,
                        is_scan=document_page.page_id in provider.scan_pages,
                    ),  # Ensure provider lines don't overflow the page or intersect
                    self.check_symbols(document_page, provider),
                ]
            )
            if self.disable_ocr:
                provider_lines_good = True

            layout_good.append(provider_lines_good)

        if not self.disable_ocr:
            misrecognized = self.misrecognized_scan_pages(
                document,
                provider,
                [page for page, good in zip(document.pages, layout_good) if good],
            )
            layout_good = [
                good and page.page_id not in misrecognized
                for page, good in zip(document.pages, layout_good)
            ]
            self.mark_misread_fonts(
                document,
                provider,
                judged_fonts,
                [page for page, good in zip(document.pages, layout_good) if good],
            )

        run_detection = [not good for good in layout_good]
        page_images = [
            page.get_image(highres=False, remove_blocks=self.ocr_remove_blocks)
            for page, bad in zip(document.pages, run_detection)
            if bad
        ]

        # Note: run_detection is longer than page_images, since it has a value for each page, not just good ones
        # Detection results and inline detection results are for every page (we use run_detection to make the list full length)
        detection_results = self.get_detection_results(page_images, run_detection)

        assert len(detection_results) == len(layout_good) == len(document.pages)
        for document_page, detection_result, provider_lines_good in zip(
            document.pages, detection_results, layout_good
        ):
            provider_lines: list[ProviderOutput] = provider.page_lines.get(
                document_page.page_id, []
            )

            # Setup detection results
            detection_boxes = []
            if detection_result:
                detection_boxes = [
                    PolygonBox(polygon=box.polygon) for box in detection_result.bboxes
                ]

            detection_boxes = sort_rows(detection_boxes)

            if provider_lines_good:
                document_page.text_extraction_method = "pdftext"

                # Mark extraction method as pdftext, since all lines are good
                for provider_line in provider_lines:
                    provider_line.line.text_extraction_method = "pdftext"

                page_lines[document_page.page_id] = provider_lines
            else:
                document_page.text_extraction_method = "surya"
                boxes_to_ocr[document_page.page_id].extend(detection_boxes)

        # Dummy lines to merge into the document - Contains no spans, will be filled in later by OCRBuilder
        ocr_lines = {document_page.page_id: [] for document_page in document.pages}
        for page_id, page_ocr_boxes in boxes_to_ocr.items():
            page_size = provider.get_page_bbox(page_id).size
            image_size = document.get_page(page_id).get_image(highres=False).size
            for box_to_ocr in page_ocr_boxes:
                line_polygon = PolygonBox(polygon=box_to_ocr.polygon).rescale(
                    image_size, page_size
                )
                ocr_lines[page_id].append(
                    ProviderOutput(
                        line=LineClass(
                            polygon=line_polygon,
                            page_id=page_id,
                            text_extraction_method="surya",
                        ),
                        spans=[],
                        chars=[],
                    )
                )

        return page_lines, ocr_lines

    def broken_layer_pages(
        self, document: Document, provider: PdfProvider
    ) -> tuple[set[int], set[str]]:
        """The pages whose layer has a font with wrong characters.

        A scan page is not checked here: its layer holds OCR errors, so a sound
        font can score nearly as low as a broken one. The second value holds
        the fonts that got a verdict.
        """
        lines: list[LayerLine] = []
        table_fonts: dict[int, set[str]] = {}
        for page in document.pages:
            if page.page_id in provider.scan_pages:
                continue
            provider_lines = provider.page_lines.get(page.page_id, [])
            lines.extend(usable_lines(page, provider_lines))
            table_fonts[page.page_id] = fonts_in_tables(page, provider_lines)
        scores = score_fonts(lines, partial(self.read_layer_lines, document))
        judged = {font for font, values in scores.items() if values}
        return broken_pages(lines, scores, table_fonts), judged

    def misrecognized_scan_pages(
        self, document: Document, provider: PdfProvider, layer_pages: list[PageGroup]
    ) -> set[int]:
        """The scan pages whose layer another OCR program filled with errors.

        Only a page that would keep its layer is read.
        """
        lines = {
            page.page_id: scan_page_lines(
                page, provider.page_lines.get(page.page_id, [])
            )
            for page in layer_pages
            if page.page_id in provider.scan_pages
        }
        scores = score_lines(lines, partial(self.read_layer_lines, document))
        return {page_id for page_id, own in scores.items() if is_misrecognized(own)}

    def mark_misread_fonts(
        self,
        document: Document,
        provider: PdfProvider,
        judged: set[str],
        layer_pages: list[PageGroup],
    ):
        """Name on each page the fonts whose letters the layer gives wrong.

        Only a font that has no verdict yet and that the output takes from the
        layer is judged. Its lines come from every page but a scan page. The
        builders after this one read the lines and the cells of such a font.
        """
        checked = [
            page for page in layer_pages if page.page_id not in provider.scan_pages
        ]
        fonts = set()
        for page in checked:
            fonts |= fonts_of_output(page, provider.page_lines.get(page.page_id, []))
        fonts -= judged
        lines = [
            line
            for page in document.pages
            if page.page_id not in provider.scan_pages
            for line in mixed_lines(
                page, provider.page_lines.get(page.page_id, []), fonts
            )
        ]
        misread = misread_fonts(lines, partial(self.read_layer_lines, document))
        for page in checked:
            page.misread_fonts = misread

    def read_layer_lines(self, document: Document, lines: list[LayerLine]) -> list[str]:
        """The raw readings of the layer lines, in their order.

        A reading cut at the token limit is empty: it holds the start of its
        line only, so it says nothing about the layer.
        """
        by_page: dict[int, list[int]] = defaultdict(list)
        for index, line in enumerate(lines):
            by_page[line.page_id].append(index)
        images, polygons = [], []
        for page_id, indexes in by_page.items():
            page = document.get_page(page_id)
            image = page.get_image(highres=True)
            images.append(image)
            polygons.append(
                [
                    PolygonBox.from_bbox(list(lines[index].bbox))
                    .rescale(page.polygon.size, image.size)
                    .fit_to_bounds((0, 0, *image.size))
                    .polygon
                    for index in indexes
                ]
            )

        longest = max((line.text for line in lines), key=len, default="")
        # A short check inside the layout phase: it shows no progress line.
        self.recognition_model.disable_tqdm = True
        results = self.recognition_model(
            images=images,
            polygons=polygons,
            recognition_batch_size=self.recognition_batch_size,
            max_tokens=reread_token_limit(longest),
        )
        readings = [""] * len(lines)
        for indexes, result in zip(by_page.values(), results, strict=True):
            for index, reading in zip(indexes, result.text_lines, strict=True):
                readings[index] = "" if reading.cut else reading.text
        return readings

    def check_line_overlaps(
        self,
        document_page: PageGroup,
        provider_lines: list[ProviderOutput],
        *,
        is_scan: bool,
    ) -> bool:
        # The font of a scan layer is a stand-in that the OCR program chose, so its
        # frame does not follow the print. A scan compares whole text boxes: with
        # the trim, pages with many misread words keep their layer.
        provider_bboxes = [
            (line.line.polygon if is_scan else line.frame or line.line.polygon).bbox
            for line in provider_lines
        ]
        # Add a small margin to account for minor overflows
        page_bbox = document_page.polygon.expand(5, 5).bbox

        for bbox in provider_bboxes:
            if bbox[0] < page_bbox[0]:
                return False
            if bbox[1] < page_bbox[1]:
                return False
            if bbox[2] > page_bbox[2]:
                return False
            if bbox[3] > page_bbox[3]:
                return False

        # The frame of a line is taller than its letters, so sound neighbor lines
        # touch. An index or a fraction still lies over its lines after the trim.
        trim = 0.0 if is_scan else self.provider_line_trim
        trimmed = []
        for line, (x0, y0, x1, y1) in zip(provider_lines, provider_bboxes):
            # The font frame of a sideways line is too wide instead of too
            # tall. Its ends can still reach a neighbor.
            dx = trim * (x1 - x0) if line.sideways else 0.0
            dy = trim * (y1 - y0)
            trimmed.append([x0 + dx, y0 + dy, x1 - dx, y1 - dy])
        intersection_matrix = matrix_intersection_area(trimmed, trimmed)
        for i, line in enumerate(provider_lines):
            intersect_counts = np.sum(
                intersection_matrix[i]
                > self.provider_line_provider_line_min_overlap_pct
            )

            # There should be one intersection with itself
            if intersect_counts > 2:
                return False

        return True

    def check_symbols(self, document_page: PageGroup, provider: PdfProvider) -> bool:
        """Whether the output would lose no symbol that the layer has as a code."""
        unused = unused_boxes(document_page)
        return all(
            bbox_center_in_blocks(box, unused)
            for box in provider.lost_symbols.get(document_page.page_id, [])
        )

    def check_layout_coverage(
        self,
        document_page: PageGroup,
        provider_lines: list[ProviderOutput],
    ):
        covered_blocks = 0
        total_blocks = 0
        large_text_blocks = 0

        layout_blocks = [
            document_page.get_block(block) for block in document_page.structure
        ]
        layout_blocks = [
            b for b in layout_blocks if b.block_type not in self.excluded_for_coverage
        ]

        layout_bboxes = [block.polygon.bbox for block in layout_blocks]
        provider_bboxes = [line.line.polygon.bbox for line in provider_lines]

        if len(layout_bboxes) == 0:
            return True

        if len(provider_bboxes) == 0:
            return False

        intersection_matrix = matrix_intersection_area(layout_bboxes, provider_bboxes)

        for idx, layout_block in enumerate(layout_blocks):
            total_blocks += 1
            intersecting_lines = np.count_nonzero(intersection_matrix[idx] > 0)

            if intersecting_lines >= self.layout_coverage_min_lines:
                covered_blocks += 1

            if (
                layout_block.polygon.intersection_pct(document_page.polygon) > 0.8
                and layout_block.block_type == BlockTypes.Text
            ):
                large_text_blocks += 1

        coverage_ratio = covered_blocks / total_blocks if total_blocks > 0 else 1
        text_okay = coverage_ratio >= self.layout_coverage_threshold

        # Model will sometimes say there is a single block of text on the page when it is blank
        if not text_okay and (total_blocks == 1 and large_text_blocks == 1):
            text_okay = True
        return text_okay

    def filter_blank_lines(self, page: PageGroup, lines: list[ProviderOutput]):
        page_size = (page.polygon.width, page.polygon.height)
        page_image = page.get_image()
        image_size = page_image.size

        good_lines = []
        for line in lines:
            line_polygon_rescaled = deepcopy(line.line.polygon).rescale(
                page_size, image_size
            )
            line_bbox = line_polygon_rescaled.fit_to_bounds((0, 0, *image_size)).bbox

            if not is_blank_image(page_image.crop(line_bbox)):
                good_lines.append(line)

        return good_lines

    def merge_blocks(
        self,
        document: Document,
        page_provider_lines: ProviderPageLines,
        page_ocr_lines: ProviderPageLines,
    ):
        for document_page in document.pages:
            provider_lines: list[ProviderOutput] = page_provider_lines[
                document_page.page_id
            ]
            ocr_lines: list[ProviderOutput] = page_ocr_lines[document_page.page_id]

            # Only one or the other will have lines
            # Filter out blank lines which come from bad provider boxes, or invisible text
            merged_lines = self.filter_blank_lines(
                document_page, provider_lines + ocr_lines
            )

            # Text extraction method is overridden later for OCRed documents
            document_page.merge_blocks(
                merged_lines,
                text_extraction_method="pdftext" if provider_lines else "surya",
                keep_chars=self.keep_chars,
            )
