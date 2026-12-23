"""Finds the blocks of a page whose visible text its text layer leaves out.

A page can hold text that its layer lacks: a label drawn as curves, or a
paragraph pasted as an image. The ink of such a block lies outside the frames
of the layer spans, so the share of that ink tells the block. A few letters
missing from a block that the layer covers stay unseen.
"""

import cv2
import numpy as np
from PIL import Image

# Gray levels by which ink differs from the median of its block. The median is
# the background, so light print on a dark fill counts as well.
MIN_CONTRAST = 60
# Ink pixels at 96 DPI below which a block holds only specks.
MIN_INK = 15
# The share of ink outside the layer at which a block counts as left out. Of
# 29600 blocks on pages with a layer, 60 lie between 0.2 and 0.9.
LEFT_OUT_SHARE = 0.5
# Pixels at 96 DPI by which a glyph may reach over the frame of its span.
SPAN_MARGIN = 2
# A straight run of ink this long, in pixels at 96 DPI, is a rule or a fill
# and no part of a letter: an underline must not outweigh its heading.
# The length is odd: an even kernel shifts the opened mask by a pixel.
RULE_LENGTH = 41

Box = list[float]


class LayerInk:
    """The ink of one page and the area that is read already."""

    def __init__(self, image: Image.Image, page_size: tuple[float, float]):
        self.gray = np.asarray(image.convert("L")).astype(np.int16)
        height, width = self.gray.shape
        self.scale_x = width / page_size[0]
        self.scale_y = height / page_size[1]
        self.covered = np.zeros((height, width), dtype=bool)

    def cover(self, box: Box, margin: int = SPAN_MARGIN):
        self.covered[self._area(box, margin)] = True

    def is_left_out(self, box: Box) -> bool:
        """Whether at least half of the ink of the box lies outside the cover."""
        area = self._area(box, 0)
        gray = self.gray[area]
        if gray.size == 0:
            return False
        ink = _without_rules(np.abs(gray - np.median(gray)) > MIN_CONTRAST)
        total = np.count_nonzero(ink)
        if total < MIN_INK:
            return False
        outside = np.count_nonzero(ink & ~self.covered[area])
        return bool(outside >= LEFT_OUT_SHARE * total)

    def _area(self, box: Box, margin: int) -> tuple[slice, slice]:
        x0, y0, x1, y1 = box
        return (
            slice(
                max(0, int(y0 * self.scale_y) - margin),
                max(0, int(y1 * self.scale_y) + margin + 1),
            ),
            slice(
                max(0, int(x0 * self.scale_x) - margin),
                max(0, int(x1 * self.scale_x) + margin + 1),
            ),
        )


def _without_rules(ink: np.ndarray) -> np.ndarray:
    mask = ink.astype(np.uint8)
    # A zero border keeps a stroke that touches the edge from reading as longer.
    border = {"borderType": cv2.BORDER_CONSTANT, "borderValue": 0}
    across = np.ones((1, RULE_LENGTH), np.uint8)
    rules = cv2.morphologyEx(mask, cv2.MORPH_OPEN, across, **border)
    rules |= cv2.morphologyEx(mask, cv2.MORPH_OPEN, across.T, **border)
    return ink & (rules == 0)
