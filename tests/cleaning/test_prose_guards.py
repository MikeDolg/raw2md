"""Tests for the zones that the prose joins must leave alone."""

from __future__ import annotations

from raw2md.cleaner import CleanOptions, clean_in_place
from raw2md.header import ConversionMethod

MD = CleanOptions(method=ConversionMethod.CLEAN)


def test_hyphenation_does_not_join_into_a_code_block_after_a_gap() -> None:
    text = (
        "The first coefficient sets the base.\n"
        "The second coefficient sets the rate.\n"
        "\n"
        "The third coeffi-\n"
        "\n"
        "```\n"
        "cient = 2\n"
        "```\n"
    )
    assert clean_in_place(text) == text


def test_cut_paragraph_does_not_join_indented_code() -> None:
    text = (
        "The pump feeds the tank while the\n"
        "\n"
        "    valve = closed\n"
        "\n"
        "The next paragraph starts here.\n"
    )
    assert clean_in_place(text, MD) == text
