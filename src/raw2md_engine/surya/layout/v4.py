"""Page layout from PP-DocLayoutV4, with list items from docling-layout-heron.

The predictor reads the page layout for the layout builder: page images in,
one `LayoutResult` per page out, boxes in image pixels. V4 has no class for a
list item, so a donor model gives them. The box rules are plain functions over
the raw boxes of one page, applied in this order: one label per query,
empty boxes dropped, the class map, formula numbers into their equation, boxes
inside a table dropped, donor boxes into the text boxes, boxes inside a table
dropped again, pictures cut off the text boxes on their sides. A box inside
another box stays unless the outer box is a table.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from PIL import Image

from raw2md_engine.surya.layout.schema import LayoutBox, LayoutResult

# The checkpoint folders under the weights folder of the engine.
CHECKPOINT = "layout/pp-doclayoutv4-2026_12_03"
DONOR_CHECKPOINT = "layout/docling-heron-2026_02_09"

# The reading order decodes over the boxes above DECODE_SCORE; KEEP_SCORE then
# drops boxes without a change to the order of the rest.
DECODE_SCORE = 0.3
KEEP_SCORE = 0.4
DONOR_SCORE = 0.4

# A formula number is in the row of an equation when they overlap vertically
# by this share of the number height.
NUMBER_ROW_OVERLAP = 0.5
# No later step removes a block inside a table, so the text of a box with this
# share of its area inside a table would repeat.
INSIDE_TABLE = 0.8
# A donor box belongs to the text box that holds this share of its area. One
# donor box replaces its text box only when it covers this share of the text
# box; a smaller lone box marks a part of a paragraph, which stays text.
DONOR_IN_TEXT = 0.7
DONOR_COVERS_TEXT = 0.7
# The engine can give a line inside a picture and a text box to the picture,
# which renders none of its lines. A picture gives up the strip of each side
# that a text box reaches into by at most this share of the picture side; a
# box deeper inside is a label of the drawing. Most figure captions inside a
# picture box reach 0.2 of its height or less.
PICTURE_EDGE = 0.25
PICTURE_LABELS = frozenset({"Picture", "Figure"})
# The labels whose lines the body renders.
TEXT_LABELS = frozenset(
    {
        "Text",
        "ListItem",
        "SectionHeader",
        "Caption",
        "Footnote",
        "Code",
        "Form",
        "TableOfContents",
    }
)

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

# The engine label of each donor class that V4 lacks; the other classes drop.
DONOR_CLASSES = {"list_item": "ListItem", "code": "Code", "form": "Form"}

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
class DonorBox:
    """One label of one donor query."""

    label: str
    score: float
    box: Bbox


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


def _owner(donor: DonorBox, boxes: list[PageBox]) -> int | None:
    """The text box that holds the largest share of the donor box, if enough."""
    shares = [
        (_share_inside(donor.box, box.box), index)
        for index, box in enumerate(boxes)
        if box.label == "Text"
    ]
    share, index = max(shares, key=lambda item: item[0], default=(0.0, None))
    return index if share >= DONOR_IN_TEXT else None


def _best_per_query(donors: list[DonorBox]) -> list[DonorBox]:
    """The best eligible label of each donor query, which is one box.

    The donor post-processing can return one query under several labels, and
    two labels of one box would count as two parts of a text box.
    """
    best: dict[Bbox, DonorBox] = {}
    for donor in donors:
        if donor.score < DONOR_SCORE or donor.label not in DONOR_CLASSES:
            continue
        if donor.box not in best or donor.score > best[donor.box].score:
            best[donor.box] = donor
    return list(best.values())


def apply_donor(boxes: list[PageBox], donors: list[DonorBox]) -> list[PageBox]:
    """Donor boxes replace or split the text box that holds them.

    The parts take the position of the text box, top to bottom. A donor box
    outside every text box drops.
    """
    parts: dict[int, list[DonorBox]] = {}
    for donor in _best_per_query(donors):
        if (index := _owner(donor, boxes)) is not None:
            parts.setdefault(index, []).append(donor)
    result: list[PageBox] = []
    for index, text in enumerate(boxes):
        held = parts.get(index, [])
        if not held or (
            len(held) == 1 and _share_inside(text.box, held[0].box) < DONOR_COVERS_TEXT
        ):
            result.append(text)
            continue
        result.extend(
            PageBox(
                DONOR_CLASSES[donor.label],
                text.position,
                donor.box,
                _rectangle(donor.box),
                donor.score,
            )
            for donor in sorted(held, key=lambda donor: donor.box[1])
        )
    return result


def _side_cut(text: Bbox, picture: Bbox) -> tuple[int, float] | None:
    """The bbox index and the new value that cut the picture off the text box.

    The cut takes the side that the text box reaches least deep into, and only
    when that depth is at most PICTURE_EDGE of the picture side.
    """
    if _share_inside(text, picture) == 0:
        return None
    width = picture[2] - picture[0]
    height = picture[3] - picture[1]
    depth, index, value = min(
        ((text[3] - picture[1]) / height, 1, text[3]),
        ((picture[3] - text[1]) / height, 3, text[1]),
        ((text[2] - picture[0]) / width, 0, text[2]),
        ((picture[2] - text[0]) / width, 2, text[0]),
    )
    return (index, value) if depth <= PICTURE_EDGE else None


def cut_pictures(boxes: list[PageBox]) -> list[PageBox]:
    """Cut each picture off the text boxes that reach into its sides.

    The text of such a box would go to the picture, and the strip it takes
    holds that text. Each cut takes at most PICTURE_EDGE of a side, so the
    cuts of opposite sides never cross.
    """
    texts = [box.box for box in boxes if box.label in TEXT_LABELS]
    result: list[PageBox] = []
    for box in boxes:
        if box.label not in PICTURE_LABELS:
            result.append(box)
            continue
        edges = list(box.box)
        for text in texts:
            if (cut := _side_cut(text, box.box)) is None:
                continue
            index, value = cut
            edges[index] = (
                max(edges[index], value) if index < 2 else min(edges[index], value)
            )
        if edges == list(box.box):
            result.append(box)
            continue
        cut_box: Bbox = (edges[0], edges[1], edges[2], edges[3])
        result.append(replace(box, box=cut_box, polygon=_rectangle(cut_box)))
    return result


def page_boxes(raw: list[RawBox], donors: list[DonorBox]) -> list[LayoutBox]:
    """The engine boxes of one page from its raw V4 and donor boxes."""
    boxes: list[PageBox] = []
    numbers: list[PageBox] = []
    for box in best_labels(raw):
        if _area(box.box) == 0:
            continue
        if box.label == FORMULA_NUMBER:
            numbers.append(_page_box(box, FORMULA_NUMBER))
        elif (label := CLASSES[box.label]) is not None:
            boxes.append(_page_box(box, label))
    for number in numbers:
        boxes = attach_number(boxes, number)
    # A donor box can stand in a table even when its text box did not.
    boxes = drop_inside_tables(apply_donor(drop_inside_tables(boxes), donors))
    boxes = cut_pictures(boxes)
    # The sort is stable, so the parts of a split text box keep their order.
    return [
        LayoutBox(
            polygon=[list(point) for point in box.polygon],
            label=box.label,
            position=box.position,
            top_k={box.label: box.score},
            confidence=box.score,
        )
        for box in sorted(boxes, key=lambda box: box.position)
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


def donor_boxes(result: dict[str, Any], id2label: dict[int, str]) -> list[DonorBox]:
    """The raw boxes of one page from the post-processing of the donor."""
    return [
        DonorBox(
            label=id2label[int(label)],
            score=float(score),
            box=tuple(float(value) for value in box),
        )
        for label, score, box in zip(
            _as_list(result["labels"]),
            _as_list(result["scores"]),
            _as_list(result["boxes"]),
            strict=True,
        )
    ]


@dataclass(frozen=True)
class Detector:
    """An object detection model of `transformers` with its image processor."""

    model: Any
    processor: Any

    @classmethod
    def load(cls, path: Path, device: str, dtype: Any) -> Detector:
        from transformers import AutoImageProcessor, AutoModelForObjectDetection

        processor = AutoImageProcessor.from_pretrained(path)
        model = AutoModelForObjectDetection.from_pretrained(path, dtype=dtype)
        return cls(model.to(device).eval(), processor)

    @property
    def id2label(self) -> dict[int, str]:
        return dict(self.model.config.id2label)

    def __call__(
        self, images: list[Image.Image], device: str, dtype: Any
    ) -> list[dict[str, Any]]:
        """The post-processed boxes of each image, in image pixels."""
        import torch

        inputs = self.processor(images=images, return_tensors="pt")
        pixel_values = inputs["pixel_values"].to(device, dtype)
        with torch.inference_mode():
            outputs = self.model(pixel_values=pixel_values)
        return list(
            self.processor.post_process_object_detection(
                outputs,
                threshold=DECODE_SCORE,
                target_sizes=[(image.height, image.width) for image in images],
            )
        )


class V4LayoutPredictor:
    """Reads the layout of pages with V4 and the list items of the donor."""

    def __init__(
        self, layout: Detector, donor: Detector, device: str, dtype: Any
    ) -> None:
        self.layout = layout
        self.donor = donor
        self.device = device
        self.dtype = dtype
        self.disable_tqdm = False

    @classmethod
    def load(cls, device: str | None = None, dtype: Any = None) -> V4LayoutPredictor:
        import torch

        from raw2md_engine.surya.settings import settings

        if settings.MODEL_DIR is None:
            raise RuntimeError("the folder of the engine weights is not set")
        device = device or settings.TORCH_DEVICE_MODEL
        dtype = dtype or torch.float32
        layout, donor = (
            Detector.load(Path(settings.MODEL_DIR) / checkpoint, device, dtype)
            for checkpoint in (CHECKPOINT, DONOR_CHECKPOINT)
        )
        return cls(layout, donor, device, dtype)

    def _detect(self, images: list[Image.Image]) -> list[list[LayoutBox]]:
        layout = self.layout(images, self.device, self.dtype)
        donor = self.donor(images, self.device, self.dtype)
        return [
            page_boxes(
                raw_boxes(page, self.layout.id2label),
                donor_boxes(items, self.donor.id2label),
            )
            for page, items in zip(layout, donor, strict=True)
        ]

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
            pages.extend(self._detect(images[start : start + batch_size]))
        return [
            LayoutResult(bboxes=boxes, image_bbox=[0, 0, image.width, image.height])
            for boxes, image in zip(pages, images, strict=True)
        ]
