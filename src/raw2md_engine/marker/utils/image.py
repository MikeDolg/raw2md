import cv2
import numpy as np
from PIL import Image

# A rule of a table spans its cell: at least this share of the crop side.
RULE_SPAN = 0.9
# Ink left beside the rules, in pixels at 192 DPI, below which a cell holds
# only specks: specks measured 2-9 px, the faintest character read 27 px.
MIN_CELL_INK = 10
# A crop with a side below this holds a line of text cut tight, where a
# stroke of a digit spans the side like a rule does.
MIN_RULE_CROP = 24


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

    A rule is a straight line over nearly the whole side of the crop; the
    edge of a filled cell reads as one too. The recognition model invents
    text on such a crop, often in a foreign script.
    """
    if is_blank_image(image, polygon):
        return True
    binarized = _binarize(np.asarray(image))
    height, width = binarized.shape
    if min(height, width) < MIN_RULE_CROP:
        return False
    # A zero border keeps a stroke that touches the edge from reading as longer.
    border = {"borderType": cv2.BORDER_CONSTANT, "borderValue": 0}
    across = np.ones((1, max(2, int(width * RULE_SPAN))), np.uint8)
    down = np.ones((max(2, int(height * RULE_SPAN)), 1), np.uint8)
    rules = cv2.morphologyEx(binarized, cv2.MORPH_OPEN, across, **border)
    rules |= cv2.morphologyEx(binarized, cv2.MORPH_OPEN, down, **border)
    # The grown mask takes the soft edge of a rule with it.
    rules = cv2.dilate(rules, np.ones((3, 3), np.uint8))
    ink = binarized & ~rules
    return int(np.count_nonzero(ink)) < MIN_CELL_INK


def _binarize(image: np.ndarray) -> np.ndarray:
    """Ink as 255 on 0: an adaptive threshold of the blurred gray image."""
    gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
    gray = cv2.GaussianBlur(gray, (7, 7), 0)
    return cv2.adaptiveThreshold(
        gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 31, 15
    )
