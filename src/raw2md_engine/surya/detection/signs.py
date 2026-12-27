"""The signs that stand left of the line boxes of a page.

The detector can start a box to the right of a tall sign: an integral, a root,
or a bracket at the start of a formula. The crop of the line then loses the
sign, and the rest still reads as a sound formula. `take_signs` moves the left
side of such a box over the ink that no box covers. In a table such ink can be
the grid, so the rule serves pages only.
"""

from __future__ import annotations

from typing import Any

import cv2
import numpy as np

# Gray levels by which ink differs from the median of the page.
MIN_CONTRAST = 60
# The least part of the box height that a sign takes.
SIGN_SHARE = 0.5
# The limits of a sign, in heights of its box. The box of a numerator alone is
# half as high as the integral beside it. The box of the denominator gets no
# such sign, which rises far above it: the foot of an integral reads as a J.
# The last digit of a line number in the margin stands 0.3 and more off.
SIGN_WIDTH = 1.2
SIGN_HEIGHT = 2.2
SIGN_GAP = 0.25
SIGN_RISE = 0.5
# The highest sign, in heights of a usual line. The box of a line that runs
# along the page edge is as high as the page.
MAX_LINES = 4
# A piece of a printed rule is narrower than this share of its height. The
# narrowest sign reaches 0.13.
RULE_WIDTH = 0.12
# Pixels at 96 DPI that the pale edge of a sign takes beside its ink.
MARGIN = 2


def free_signs(gray: Any, boxes: Any) -> Any:
    """The frames of the ink that no box covers, one for each printed sign.

    A box edge can cut a sign into pieces. The pieces have one label, because
    the labels come from the whole ink.
    """
    ink = np.abs(gray.astype(np.int16) - np.median(gray)) > MIN_CONTRAST
    _, labels = cv2.connectedComponents(ink.astype(np.uint8), connectivity=8)
    for x0, y0, x1, y1 in np.maximum(boxes, 0).astype(int):
        labels[y0:y1, x0:x1] = 0
    ys, xs = np.nonzero(labels)
    order = np.argsort(labels[ys, xs], kind="stable")
    ys, xs = ys[order], xs[order]
    starts = np.flatnonzero(np.diff(labels[ys, xs], prepend=0))
    if len(starts) == 0:
        return np.zeros((0, 4))
    lows = [np.minimum.reduceat(v, starts) for v in (xs, ys)]
    highs = [np.maximum.reduceat(v, starts) + 1 for v in (xs, ys)]
    return np.stack([*lows, *highs], 1).astype(float)


def take_signs(gray: Any, quads: Any) -> Any:
    """The quads of the lines, each with the signs to its left.

    `gray` is the page image. A sign goes to the one box that it overlaps most
    in height. The next sign can follow the first: a root after a bracket.
    """
    if len(quads) == 0:
        return quads
    quads = np.array(quads, float)
    boxes = np.concatenate([quads.min(1), quads.max(1)], 1)
    height = boxes[:, 3] - boxes[:, 1]
    signs = free_signs(gray, boxes)
    width, tall = signs[:, 2] - signs[:, 0], signs[:, 3] - signs[:, 1]
    signs = signs[
        (tall <= MAX_LINES * np.median(height)) & (width >= RULE_WIDTH * tall)
    ]
    # From the right, so a sign finds the box that already took the sign before.
    for x0, y0, x1, y1 in signs[np.argsort(-signs[:, 2])]:
        shared = np.minimum(boxes[:, 3], y1) - np.maximum(boxes[:, 1], y0)
        gap = boxes[:, 0] - x1
        fits = (
            (shared >= SIGN_SHARE * height)
            & (x0 < boxes[:, 0])
            & (gap <= SIGN_GAP * height)
            & (boxes[:, 1] - y0 <= SIGN_RISE * height)
            & (x1 - x0 <= SIGN_WIDTH * height)
            & (y1 - y0 <= SIGN_HEIGHT * height)
        )
        if fits.any():
            line = int(np.argmax(np.where(fits, shared, 0)))
            boxes[line, 0] = min(boxes[line, 0], max(0.0, x0 - MARGIN))
    moved = boxes[:, 0] < quads[:, :, 0].min(1)
    for line in np.flatnonzero(moved):
        left = np.argsort(quads[line, :, 0], kind="stable")[:2]
        quads[line, left, 0] = boxes[line, 0]
    return quads
