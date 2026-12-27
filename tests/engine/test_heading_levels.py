"""Heading levels follow the line heights and leave no gap under a parent."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from ._helpers import Loader

# Clusters of different sizes: equal sizes would hide a height that loses its
# cluster label.
_HEIGHTS = [30.0] + [20.0] * 2 + [14.0] * 3 + [11.0] * 6
_LEVELS = {30.0: 1, 20.0: 2, 14.0: 3, 11.0: 4}


def _orders() -> list[list[float]]:
    rising = sorted(_HEIGHTS)
    falling = rising[::-1]
    return [
        rising,
        falling,
        rising[::2] + rising[1::2],
        falling[1::3] + falling[::3] + falling[2::3],
        rising[5:] + rising[:5],
    ]


# The levels of `_orders`: a heading that skips a level stands one level
# under its parent.
_NESTED = [
    [4, 4, 4, 4, 4, 4, 3, 3, 3, 2, 2, 1],
    [1, 2, 2, 3, 3, 3, 4, 4, 4, 4, 4, 4],
    [4, 4, 4, 3, 3, 2, 3, 3, 3, 3, 2, 1],
    [2, 3, 4, 4, 1, 2, 3, 3, 2, 3, 4, 4],
    [4, 3, 3, 3, 2, 2, 1, 2, 2, 2, 2, 2],
]


def _header(engine: Loader, block_id: int, height: float) -> SimpleNamespace:
    block_types = engine("marker.schema").BlockTypes
    return SimpleNamespace(
        id=block_id,
        block_type=block_types.SectionHeader,
        structure=[],
        line_height=lambda document: height,
        heading_level=None,
        ignore_for_output=False,
    )


def _document(
    blocks: list[SimpleNamespace], output: list[SimpleNamespace] | None = None
) -> SimpleNamespace:
    """A one-page document; `output` is the output order when it differs."""
    return SimpleNamespace(
        pages=[SimpleNamespace(children=blocks)],
        contained_blocks=lambda block_types: blocks if output is None else output,
    )


@pytest.mark.parametrize(
    ("heights", "levels"), list(zip(_orders(), _NESTED, strict=True))
)
def test_levels_follow_heights_in_any_order(
    engine: Loader, heights: list[float], levels: list[int]
) -> None:
    blocks = [_header(engine, i, h) for i, h in enumerate(heights)]
    document = _document(blocks)
    processor = engine("marker.processors.sectionheader").SectionHeaderProcessor

    processor.__call__(object.__new__(processor), document)

    assert [b.heading_level for b in blocks] == levels


@pytest.mark.parametrize("heights", _orders())
def test_ranges_run_from_the_tallest_cluster(
    engine: Loader, heights: list[float]
) -> None:
    processor = engine("marker.processors.sectionheader").SectionHeaderProcessor

    ranges = processor.bucket_headings(object.__new__(processor), heights)

    assert ranges == [(30.0, 30.0), (20.0, 20.0), (14.0, 14.0), (11.0, 11.0)]


def test_headers_without_lines_take_no_cluster(engine: Loader) -> None:
    processor = engine("marker.processors.sectionheader").SectionHeaderProcessor
    heights = _HEIGHTS + [0.0] * 4

    ranges = processor.bucket_headings(object.__new__(processor), heights)

    assert ranges == [(30.0, 30.0), (20.0, 20.0), (14.0, 14.0), (11.0, 11.0)]


def test_empty_header_keeps_the_default_level(engine: Loader) -> None:
    blocks = [_header(engine, i, h) for i, h in enumerate(_HEIGHTS)]
    empty = _header(engine, 99, 0.0)
    blocks.append(empty)
    document = _document(blocks)
    processor = engine("marker.processors.sectionheader").SectionHeaderProcessor

    processor.__call__(object.__new__(processor), document)

    assert empty.heading_level == processor.default_level
    assert [b.heading_level for b in blocks[:-1]] == [_LEVELS[h] for h in _HEIGHTS]


@pytest.mark.parametrize(
    ("heights", "ranges"),
    [
        # 13 and 14 differ by under a tenth: one level of the two.
        (
            [30.0] + [20.0] * 2 + [14.0] * 3 + [13.0] * 6,
            [(30.0, 30.0), (20.0, 20.0), (13.0, 14.0)],
        ),
        # Every neighbor is close: the whole ladder is one level.
        ([12.0] * 2 + [12.5] * 3 + [13.0] * 3 + [13.5] * 3, [(12.0, 13.5)]),
    ],
)
def test_close_clusters_share_a_level(
    engine: Loader, heights: list[float], ranges: list[tuple[float, float]]
) -> None:
    processor = engine("marker.processors.sectionheader").SectionHeaderProcessor

    assert processor.bucket_headings(object.__new__(processor), heights) == ranges


def _nested(
    engine: Loader, levels: list[int], hidden: tuple[int, ...] = ()
) -> list[int]:
    """The levels after the nesting; `hidden` headers do not reach the output."""
    blocks = [_header(engine, i, 0.0) for i in range(len(levels))]
    for i, block in enumerate(blocks):
        block.heading_level = levels[i]
        block.ignore_for_output = i in hidden
    processor = engine("marker.processors.sectionheader").SectionHeaderProcessor

    processor.nest_levels(object.__new__(processor), _document(blocks))

    return [block.heading_level for block in blocks]


@pytest.mark.parametrize(
    ("levels", "nested"),
    [
        # Children of one parent stay on one level.
        ([1, 3, 3], [1, 2, 2]),
        # A heading under a moved one moves with it.
        ([1, 3, 4, 3], [1, 2, 3, 2]),
        # The next chapter closes the gap of its own.
        ([1, 3, 3, 1, 4, 2, 3], [1, 2, 2, 1, 2, 2, 3]),
        # Nothing stands above the first heading, so it keeps its level.
        ([3, 3, 4, 2, 4], [3, 3, 4, 2, 3]),
        # No gap, no change.
        ([1, 2, 3, 2, 1, 2], [1, 2, 3, 2, 1, 2]),
    ],
)
def test_heading_stands_within_one_level_of_its_parent(
    engine: Loader, levels: list[int], nested: list[int]
) -> None:
    assert _nested(engine, levels) == nested


def test_hidden_header_is_no_parent(engine: Loader) -> None:
    assert _nested(engine, [1, 2, 3, 3], hidden=(1,)) == [1, 2, 2, 2]


def test_nesting_follows_the_output_order(engine: Loader) -> None:
    # The page holds the tall header last, and the output prints it first.
    blocks = [_header(engine, i, h) for i, h in enumerate([*_HEIGHTS[1:], 30.0])]
    first = [_header(engine, 99, 11.0)]
    output = [blocks[-1], *first, *blocks[:-1]]
    document = _document(first + blocks, output)
    processor = engine("marker.processors.sectionheader").SectionHeaderProcessor

    processor.__call__(object.__new__(processor), document)

    assert [b.heading_level for b in output[:3]] == [1, 2, 2]
