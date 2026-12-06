"""Page layout from PP-DocLayoutV4.

The predictor stands in for the surya `LayoutPredictor` behind the same call:
page images in, one `LayoutResult` per page out, boxes in image pixels. The
box rules are plain functions over the raw boxes of one page, applied in this
order: one label per query, the class map, formula numbers into their
equation, boxes inside a table dropped, empty boxes dropped. Unlike the surya
predictor, a box inside another box stays unless the outer box is a table.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from PIL import Image

from raw2md_engine.surya.layout.schema import LayoutBox, LayoutResult

# The checkpoint folder under the weights folder of the engine.
CHECKPOINT = "layout/pp-doclayoutv4-2026_12_03"

# The reading order decodes over the boxes above DECODE_SCORE; KEEP_SCORE then
# drops boxes without a change to the order of the rest.
DECODE_SCORE = 0.3
KEEP_SCORE = 0.4

# A formula number is in the row of an equation when they overlap vertically
# by this share of the number height.
NUMBER_ROW_OVERLAP = 0.5
# No later step removes a block inside a table, so the text of a box with this
# share of its area inside a table would repeat.
INSIDE_TABLE = 0.8

FORMULA_NUMBER = "formula_number"

# The engine label of each V4 class. None: no block, because a text line
# carries an inline formula. FORMULA_NUMBER goes to its equation instead.
CLASSES: dict[str, str | None] = {
    "text": "Text",
    "abstract": "Text",
    "vertical_text": "Text",
    "reference": "Text",
    "reference_content": "ListItem",
    "aside_text": "PageHeader",
    "header": "PageHeader",
    "header_image": "PageHeader",
    "footer": "PageFooter",
    "footer_image": "PageFooter",
    "number": "PageFooter",
    "paragraph_title": "SectionHeader",
    "doc_title": "SectionHeader",
    "figure_title": "Caption",
    "content": "TableOfContents",
    "table": "Table",
    "image": "Picture",
    "seal": "Picture",
    "chart": "Figure",
    "display_formula": "Equation",
    "footnote": "Footnote",
    "vision_footnote": "Footnote",
    "algorithm": "Code",
    "inline_formula": None,
}

_BATCH_SIZE = 8

Bbox = tuple[float, float, float, float]
Polygon = tuple[tuple[float, float], ...]


@dataclass(frozen=True)
class RawBox:
    """One label of one V4 query; a query can carry several labels."""

    label: str
    score: float
    box: Bbox
    polygon: Polygon
    order: int


@dataclass(frozen=True)
class PageBox:
    """A box with its engine label and its reading position."""

    label: str
    position: int
    box: Bbox
    polygon: Polygon
    score: float


def _area(box: Bbox) -> float:
    return max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])


def _share_inside(inner: Bbox, outer: Bbox) -> float:
    area = _area(inner)
    if area == 0:
        return 0.0
    width = min(inner[2], outer[2]) - max(inner[0], outer[0])
    height = min(inner[3], outer[3]) - max(inner[1], outer[1])
    return max(0.0, width) * max(0.0, height) / area


def _rectangle(box: Bbox) -> Polygon:
    x0, y0, x1, y1 = box
    return ((x0, y0), (x1, y0), (x1, y1), (x0, y1))


def best_labels(raw: list[RawBox]) -> list[RawBox]:
    """The best label of each query at KEEP_SCORE or above, in reading order."""
    best: dict[int, RawBox] = {}
    for box in raw:
        if box.score < KEEP_SCORE:
            continue
        if box.order not in best or box.score > best[box.order].score:
            best[box.order] = box
    return [best[order] for order in sorted(best)]


def _page_box(raw: RawBox, label: str) -> PageBox:
    return PageBox(label, raw.order, raw.box, raw.polygon, raw.score)


def _row_gap(number: Bbox, equation: Bbox) -> float | None:
    """The horizontal gap from the number center to an equation of its row."""
    height = number[3] - number[1]
    overlap = min(number[3], equation[3]) - max(number[1], equation[1])
    if overlap < NUMBER_ROW_OVERLAP * height:
        return None
    center = (number[0] + number[2]) / 2
    return max(equation[0] - center, center - equation[2], 0.0)


def attach_number(boxes: list[PageBox], number: PageBox) -> list[PageBox]:
    """Grow the nearest equation of the number row over it, or keep it as text."""
    gaps = [
        (gap, index)
        for index, box in enumerate(boxes)
        if box.label == "Equation"
        and (gap := _row_gap(number.box, box.box)) is not None
    ]
    if not gaps:
        return [*boxes, replace(number, label="Text")]
    _, index = min(gaps)
    target = boxes[index]
    grown = (
        min(target.box[0], number.box[0]),
        min(target.box[1], number.box[1]),
        max(target.box[2], number.box[2]),
        max(target.box[3], number.box[3]),
    )
    result = list(boxes)
    result[index] = replace(target, box=grown, polygon=_rectangle(grown))
    return result


def drop_inside_tables(boxes: list[PageBox]) -> list[PageBox]:
    tables = [box.box for box in boxes if box.label == "Table"]
    return [
        box
        for box in boxes
        if box.label == "Table"
        or all(_share_inside(box.box, table) < INSIDE_TABLE for table in tables)
    ]


def page_boxes(raw: list[RawBox]) -> list[LayoutBox]:
    """The engine boxes of one page from its raw V4 boxes."""
    boxes: list[PageBox] = []
    numbers: list[PageBox] = []
    for box in best_labels(raw):
        if box.label == FORMULA_NUMBER:
            numbers.append(_page_box(box, FORMULA_NUMBER))
        elif (label := CLASSES[box.label]) is not None:
            boxes.append(_page_box(box, label))
    for number in numbers:
        boxes = attach_number(boxes, number)
    boxes = drop_inside_tables(boxes)
    return [
        LayoutBox(
            polygon=[list(point) for point in box.polygon],
            label=box.label,
            position=box.position,
            top_k={box.label: box.score},
            confidence=box.score,
        )
        for box in sorted(boxes, key=lambda box: box.position)
        if box.box[2] > box.box[0] and box.box[3] > box.box[1]
    ]


def _as_list(values: Any) -> list[Any]:
    return values.tolist() if hasattr(values, "tolist") else list(values)


def raw_boxes(result: dict[str, Any], id2label: dict[int, str]) -> list[RawBox]:
    """The raw boxes of one page from the post-processing of `transformers`."""
    return [
        RawBox(
            label=id2label[int(label)],
            score=float(score),
            box=tuple(float(value) for value in box),
            polygon=tuple((float(x), float(y)) for x, y in polygon),
            order=int(order),
        )
        for label, score, box, polygon, order in zip(
            _as_list(result["labels"]),
            _as_list(result["scores"]),
            _as_list(result["boxes"]),
            _as_list(result["polygon_points"]),
            _as_list(result["order_seq"]),
            strict=True,
        )
    ]


class V4LayoutPredictor:
    """Stands in for the surya `LayoutPredictor` with the boxes of V4."""

    def __init__(self, model: Any, processor: Any, device: str, dtype: Any) -> None:
        self.model = model
        self.processor = processor
        self.device = device
        self.dtype = dtype
        self.disable_tqdm = False

    @classmethod
    def load(cls, device: str | None = None, dtype: Any = None) -> V4LayoutPredictor:
        import torch
        from transformers import AutoImageProcessor, AutoModelForObjectDetection

        from raw2md_engine.surya.settings import settings

        if settings.MODEL_DIR is None:
            raise RuntimeError("the folder of the engine weights is not set")
        path = Path(settings.MODEL_DIR) / CHECKPOINT
        device = device or settings.TORCH_DEVICE_MODEL
        dtype = dtype or torch.float32
        processor = AutoImageProcessor.from_pretrained(path)
        model = AutoModelForObjectDetection.from_pretrained(path, dtype=dtype)
        return cls(model.to(device).eval(), processor, device, dtype)

    def _detect(self, images: list[Image.Image]) -> list[list[RawBox]]:
        import torch

        inputs = self.processor(images=images, return_tensors="pt")
        pixel_values = inputs["pixel_values"].to(self.device, self.dtype)
        with torch.inference_mode():
            outputs = self.model(pixel_values=pixel_values)
        results = self.processor.post_process_object_detection(
            outputs,
            threshold=DECODE_SCORE,
            target_sizes=[(image.height, image.width) for image in images],
        )
        id2label = self.model.config.id2label
        return [raw_boxes(result, id2label) for result in results]

    def __call__(
        self, images: list[Image.Image], batch_size: int = _BATCH_SIZE, top_k: int = 5
    ) -> list[LayoutResult]:
        from tqdm import tqdm

        images = [
            image if image.mode == "RGB" else image.convert("RGB") for image in images
        ]
        pages: list[list[LayoutBox]] = []
        for start in tqdm(
            range(0, len(images), batch_size),
            desc="Recognizing Layout",
            disable=self.disable_tqdm,
        ):
            batch = images[start : start + batch_size]
            pages.extend(page_boxes(raw) for raw in self._detect(batch))
        return [
            LayoutResult(bboxes=boxes, image_bbox=[0, 0, image.width, image.height])
            for boxes, image in zip(pages, images, strict=True)
        ]
