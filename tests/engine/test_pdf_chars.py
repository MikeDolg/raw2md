"""The two UTF-16 halves of a code point in a text layer make one character."""

from __future__ import annotations

from types import ModuleType
from typing import Any

import pytest

from ._helpers import Loader

_HEIGHT = 100.0
# Invented math letters above U+FFFF and their UTF-16 halves.
_THETA = "\U0001d703"
_ALPHA = "\U0001d6fc"
_HIGH = 0xD835
_THETA_LOW = 0xDF03
_ALPHA_LOW = 0xDEFC


class _TextPage:
    """A text page of code units, one box of width 5 for each, left to right."""

    def __init__(self, codes: list[int]) -> None:
        self.codes = codes

    def count_chars(self) -> int:
        return len(self.codes)

    def get_charbox(self, index: int, loose: bool) -> tuple[float, ...]:
        del loose
        return (10.0 * index, 20.0, 10.0 * index + 5.0, 30.0)


def _read(
    engine: Loader, monkeypatch: pytest.MonkeyPatch, codes: list[int]
) -> list[dict[str, Any]]:
    chars: ModuleType = engine("pdftext.pdf.chars")
    raw = chars.pdfium_c
    monkeypatch.setattr(raw, "FPDFText_GetUnicode", lambda page, i: page.codes[i])
    monkeypatch.setattr(raw, "FPDFText_GetCharAngle", lambda page, i: 0.0)
    monkeypatch.setattr(raw, "FPDFText_GetFontSize", lambda page, i: 10.0)
    monkeypatch.setattr(raw, "FPDFText_GetFontWeight", lambda page, i: 400)
    monkeypatch.setattr(chars, "get_fontname", lambda page, i: ("Invented", 0))
    result: list[dict[str, Any]] = chars.get_chars(
        _TextPage(codes), [0.0, 0.0, 200.0, _HEIGHT], 0
    )
    return result


def _texts(chars: list[dict[str, Any]]) -> list[tuple[str, int]]:
    return [(c["char"], c["char_idx"]) for c in chars]


def test_a_pair_becomes_one_character_with_both_boxes(
    engine: Loader, monkeypatch: pytest.MonkeyPatch
) -> None:
    chars = _read(engine, monkeypatch, [ord("a"), _HIGH, _THETA_LOW, ord("b")])

    assert _texts(chars) == [("a", 0), (_THETA, 1), ("b", 3)]
    assert list(chars[1]["bbox"].bbox) == [10.0, 70.0, 25.0, 80.0]


def test_two_pairs_in_a_row(engine: Loader, monkeypatch: pytest.MonkeyPatch) -> None:
    chars = _read(engine, monkeypatch, [_HIGH, _THETA_LOW, _HIGH, _ALPHA_LOW])

    assert _texts(chars) == [(_THETA, 0), (_ALPHA, 2)]


def test_a_pair_at_the_end_of_a_page(
    engine: Loader, monkeypatch: pytest.MonkeyPatch
) -> None:
    chars = _read(engine, monkeypatch, [ord("a"), _HIGH, _THETA_LOW])

    assert _texts(chars) == [("a", 0), (_THETA, 1)]


@pytest.mark.parametrize(
    "codes",
    [
        [ord("a"), _HIGH],
        [_HIGH, ord("a")],
        [_THETA_LOW, ord("a")],
        [_THETA_LOW, _HIGH],
    ],
)
def test_a_lone_half_stays_alone_and_the_text_cleanup_drops_it(
    engine: Loader, monkeypatch: pytest.MonkeyPatch, codes: list[int]
) -> None:
    chars = _read(engine, monkeypatch, codes)
    cleanup = engine("pdftext.postprocessing").postprocess_text

    assert _texts(chars) == [(chr(code), i) for i, code in enumerate(codes)]
    assert cleanup("".join(c["char"] for c in chars)) in ("", "a")
