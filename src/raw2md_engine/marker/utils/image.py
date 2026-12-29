import cv2
import numpy as np
from PIL import Image, ImageOps

# A rule of a table spans its cell: at least this share of the crop side.
RULE_SPAN = 0.9
# Ink left beside the rules, in pixels at 192 DPI, below which a cell holds
# only specks: specks measured 2-9 px, the faintest character read 27 px.
MIN_CELL_INK = 10
# A stroke is darker than its own background: the closing of the crop by a
# square of this side at 192 DPI. A fill wider than the square is background,
# and so is a stroke as wide as 2 mm.
STROKE_SPAN = 15
# Gray levels by which a stroke is darker than its background: faint print on
# white measured 85, a gray rule over a fill 72.
MIN_STROKE_CONTRAST = 30
# Mean gray level below which a crop is light print on a dark fill.
DARK_FILL = 110


def is_blank_image(image: Image.Image, polygon: list[list[int]] | None = None) -> bool:
    image = np.asarray(image)
    if image is None or image.size == 0 or image.shape[0] == 0 or image.shape[1] == 0:
        # Handle empty image case
        return True

    if polygon is not None:
        rounded_polys = [[int(corner[0]), int(corner[1])] for corner in polygon]
        if (
            rounded_polys[0] == rounded_polys[1]
            and rounded_polys[2] == rounded_polys[3]
        ):
            return True

    binarized = _binarize(image)

    num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(
        binarized, connectivity=8
    )
    cleaned = np.zeros_like(binarized)
    for i in range(1, num_labels):  # skip background
        cleaned[labels == i] = 255

    kernel = np.ones((1, 5), np.uint8)
    dilated = cv2.dilate(cleaned, kernel, iterations=3)
    b = dilated / 255
    return bool(b.sum() == 0)


def is_blank_cell(image: Image.Image, polygon: list[list[int]] | None = None) -> bool:
    """A table cell crop with no ink but the rules of the table and specks.

    A rule is a straight line over nearly the whole side of the crop. Rules
    and ink are strokes darker than their own background, so a fill is
    neither: next to a fill, a local threshold breaks a rule into short
    pieces and marks the edge of the fill. The recognition model invents
    text on such a crop, often in a foreign script. A crop on a dark fill is
    inverted first, so that its light strokes are the ink.
    """
    gray = np.asarray(image.convert("L"))
    if gray.size and gray.mean() < DARK_FILL:
        image = ImageOps.invert(image.convert("RGB"))
    if is_blank_image(image, polygon):
        return True
    pixels = np.asarray(image)
    strokes = stroke_mask(pixels)
    height, width = strokes.shape
    # A zero border keeps a stroke that touches the edge from reading as longer.
    border = {"borderType": cv2.BORDER_CONSTANT, "borderValue": 0}
    across = np.ones((1, max(2, int(width * RULE_SPAN))), np.uint8)
    down = np.ones((max(2, int(height * RULE_SPAN)), 1), np.uint8)
    rules = cv2.morphologyEx(strokes, cv2.MORPH_OPEN, across, **border)
    rules |= cv2.morphologyEx(strokes, cv2.MORPH_OPEN, down, **border)
    # The grown masks take the soft edge of a stroke with them.
    grow = np.ones((3, 3), np.uint8)
    rules = cv2.dilate(rules, grow)
    # The local threshold measures the ink, as the specks were measured.
    ink = _binarize(pixels) & cv2.dilate(strokes, grow) & ~rules
    return int(np.count_nonzero(ink)) < MIN_CELL_INK


def stroke_mask(image: np.ndarray) -> np.ndarray:
    """Strokes as 255 on 0: pixels darker than the closing of the gray image."""
    gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
    square = np.ones((STROKE_SPAN, STROKE_SPAN), np.uint8)
    contrast = cv2.morphologyEx(gray, cv2.MORPH_BLACKHAT, square)
    return np.where(contrast > MIN_STROKE_CONTRAST, 255, 0).astype(np.uint8)


def _binarize(image: np.ndarray) -> np.ndarray:
    """Ink as 255 on 0: an adaptive threshold of the blurred gray image."""
    gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
    gray = cv2.GaussianBlur(gray, (7, 7), 0)
    return cv2.adaptiveThreshold(
        gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 31, 15
    )
