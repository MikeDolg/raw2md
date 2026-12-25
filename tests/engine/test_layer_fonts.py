"""The comparison of the fonts of a text layer with a reading of their lines."""

from __future__ import annotations

import types
import unicodedata
from typing import Any

import pytest

from ._helpers import Loader

_PAGE = (600.0, 800.0)
_BOX = (40.0, 100.0, 400.0, 118.0)
_TEXT = "The invented pump lifts water to the upper tank"
# Longer than a line that the font check compares.
_LONG_TEXT = " ".join([_TEXT] * 3)
_FONT = "ABCDEF+Invented-Roman"
_SYMBOL = "ABCDEF+Invented-Symbol"
_ALPHA = chr(0x03B1)


@pytest.fixture
def fonts(engine: Loader) -> types.ModuleType:
    return engine("marker.builders.layer_fonts")


def _shift(text: str) -> str:
    """The layer of a font whose map moves each letter by three."""
    return "".join(chr(ord(char) + 3) if char.isalpha() else char for char in text)


class _Page:
    """A page with layout blocks and the layer lines of its provider."""

    def __init__(self, engine: Loader) -> None:
        self.engine = engine
        self.page = engine("marker.schema.groups.page").PageGroup(
            polygon=self._box((0.0, 0.0, *_PAGE)), page_id=7, structure=[], children=[]
        )
        self.lines: list[Any] = []

    def _box(self, box: tuple[float, float, float, float]) -> Any:
        return self.engine("marker.schema.polygon").PolygonBox.from_bbox(list(box))

    def block(self, name: str, box: tuple[float, float, float, float]) -> None:
        block_type = getattr(self.engine("marker.schema").BlockTypes, name)
        block_class = self.engine("marker.schema.registry").get_block_class(block_type)
        block = block_class(polygon=self._box(box), page_id=7)
        self.page.add_structure(self.page.add_full_block(block))

    def line(
        self,
        *spans: tuple[str, str],
        box: tuple[float, float, float, float] = _BOX,
    ) -> None:
        text_module = self.engine("marker.schema.text")
        self.lines.append(
            self.engine("marker.providers").ProviderOutput(
                line=text_module.Line(polygon=self._box(box), page_id=7),
                spans=[
                    text_module.Span(
                        polygon=self._box(box),
                        page_id=7,
                        text=text,
                        font=font,
                        font_weight=400,
                        font_size=12,
                        minimum_position=0,
                        maximum_position=len(text),
                        formats=["plain"],
                    )
                    for text, font in spans
                ],
            )
        )

    def usable(self) -> list[Any]:
        module = self.engine("marker.builders.layer_fonts")
        lines: list[Any] = module.usable_lines(self.page, self.lines)
        return lines

    def mixed(self, *fonts: str) -> list[Any]:
        module = self.engine("marker.builders.layer_fonts")
        lines: list[Any] = module.mixed_lines(self.page, self.lines, set(fonts))
        return lines

    def of_scan(self) -> list[str]:
        module = self.engine("marker.builders.layer_fonts")
        lines: list[Any] = module.scan_page_lines(self.page, self.lines)
        assert all((line.page_id, line.font) == (7, "") for line in lines)
        return [line.text for line in lines]

    def in_output(self) -> set[str]:
        module = self.engine("marker.builders.layer_fonts")
        fonts: set[str] = module.fonts_of_output(self.page, self.lines)
        return fonts

    def in_tables(self) -> set[str]:
        module = self.engine("marker.builders.layer_fonts")
        fonts: set[str] = module.fonts_in_tables(self.page, self.lines)
        return fonts


def test_line_of_one_font_is_usable(engine: Loader) -> None:
    page = _Page(engine)
    page.line((f" {_TEXT}", _FONT), (" ", "Other"), (" daily ", _FONT))

    (line,) = page.usable()

    assert (line.page_id, line.font, line.bbox) == (7, _FONT, _BOX)
    assert line.text == f"{_TEXT}  daily"


def test_line_of_two_fonts_is_not_usable(engine: Loader) -> None:
    page = _Page(engine)
    page.line((_TEXT, _FONT), ("daily", "Other"))
    assert page.usable() == []


@pytest.mark.parametrize(
    ("text", "count"),
    [("a" * 14 + " 2026", 0), ("a" * 15, 1), ("a" * 110, 1), ("a" * 111, 0)],
)
def test_length_of_a_usable_line(engine: Loader, text: str, count: int) -> None:
    page = _Page(engine)
    page.line((text, _FONT))
    assert len(page.usable()) == count


def test_line_of_formula_symbols_is_not_usable(engine: Loader) -> None:
    page = _Page(engine)
    page.line(("a b x c y N a b x c y N k dV dF k dV dF", _FONT))
    assert page.usable() == []


def test_vertical_line_is_not_usable(engine: Loader) -> None:
    page = _Page(engine)
    page.line((_TEXT, _FONT), box=(40.0, 100.0, 58.0, 460.0))
    assert page.usable() == []


@pytest.mark.parametrize(
    ("name", "count"),
    [
        ("Picture", 0),
        ("Figure", 0),
        ("Table", 0),
        ("Form", 0),
        ("TableOfContents", 0),
        ("Text", 1),
    ],
)
def test_line_inside_a_block(engine: Loader, name: str, count: int) -> None:
    page = _Page(engine)
    page.block(name, (0.0, 50.0, 600.0, 300.0))
    page.line((_TEXT, _FONT))
    assert len(page.usable()) == count


def test_line_below_a_picture_is_usable(engine: Loader) -> None:
    page = _Page(engine)
    page.block("Picture", (0.0, 0.0, 600.0, 105.0))
    page.line((_TEXT, _FONT))
    assert len(page.usable()) == 1


@pytest.mark.parametrize(("top", "count"), [(109.0, 0), (117.0, 2), (118.0, 2)])
def test_lines_across_each_other(engine: Loader, top: float, count: int) -> None:
    page = _Page(engine)
    page.line((_TEXT, _FONT))
    page.line((_TEXT, "Hidden"), box=(40.0, top, 400.0, top + 18.0))
    assert len(page.usable()) == count


@pytest.mark.parametrize(
    ("name", "fonts"),
    [
        ("Table", {_FONT, "Digits"}),
        ("Form", {_FONT, "Digits"}),
        ("TableOfContents", {_FONT, "Digits"}),
        ("Picture", set()),
        ("Figure", set()),
        ("Text", set()),
    ],
)
def test_fonts_in_tables(engine: Loader, name: str, fonts: set[str]) -> None:
    page = _Page(engine)
    page.block(name, (0.0, 50.0, 600.0, 300.0))
    page.line(("Mass", _FONT), (" ", "Blank"), ("-", "Dash"), ("7", "Digits"))
    page.line((_TEXT, "Below"), box=(40.0, 400.0, 400.0, 418.0))
    assert page.in_tables() == fonts


@pytest.mark.parametrize("count", [0, 1, 2, 3, 10, 100])
def test_spread_names_each_index_once(fonts: types.ModuleType, count: int) -> None:
    assert sorted(fonts.spread_order(count)) == list(range(count))


def test_spread_starts_evenly(fonts: types.ModuleType) -> None:
    assert fonts.spread_order(90)[:3] == [45, 15, 75]


def _line(fonts: types.ModuleType, page_id: int, text: str, font: str = _FONT) -> Any:
    return fonts.LayerLine(page_id, font, text, _BOX)


def test_sample_takes_a_line_of_each_page_first(fonts: types.ModuleType) -> None:
    lines = [_line(fonts, page, f"{page}-{n}") for page in (4, 2) for n in range(3)]

    order = [line.text for line in fonts.sample_order(lines)]

    assert order == ["4-1", "2-1", "4-0", "2-0", "4-2", "2-2"]


def test_sample_spreads_over_the_pages(fonts: types.ModuleType) -> None:
    lines = [_line(fonts, page, _TEXT) for page in range(90)]
    assert [line.page_id for line in fonts.sample_order(lines)[:3]] == [45, 15, 75]


def test_lookalikes_are_letters_of_two_scripts(fonts: types.ModuleType) -> None:
    for code, latin in fonts.LATIN_LOOKALIKES.items():
        assert unicodedata.name(chr(code)).startswith("CYRILLIC SMALL LETTER")
        assert unicodedata.name(latin).startswith("LATIN SMALL LETTER")


@pytest.mark.parametrize(
    ("layer", "reading"),
    [
        ("The pump, model 7", "**the pump model 7**"),
        ("ﬁne ﬂow", "fine flow"),
        ("d" + chr(0xB4) + "ebit", "débit"),
        ("angle of 30", r"angle \( \mathrm { o f } \) 30"),
        ("first second", "<fcel>first<fcel>second<nl>"),
        (chr(0x0441) + chr(0x043E) + "de", "code"),
        ("angle " + _ALPHA, r"angle \(\alpha\)"),
        ("shear " + chr(0x03BB), r"shear \(\lambda\)"),
        ("strain " + chr(0x03B5), r"strain \(\varepsilon\)"),
        ("step " + chr(0x0394) + "h", r"step \(\Delta h\)"),
    ],
)
def test_equal_text_in_other_markup(
    fonts: types.ModuleType, layer: str, reading: str
) -> None:
    assert fonts.similarity(layer, reading) == 1.0


def test_shifted_letters_are_not_similar(fonts: types.ModuleType) -> None:
    assert fonts.similarity(_shift(_TEXT), _TEXT) < 0.45


@pytest.mark.parametrize("reading", ["", "  ", "...", "<fcel>"])
def test_empty_reading_has_no_similarity(fonts: types.ModuleType, reading: str) -> None:
    assert fonts.similarity(_TEXT, reading) is None


class _Reader:
    """Reads each line as printed; the pages in `blank` read as empty."""

    def __init__(self, printed: str = _TEXT, blank: tuple[int, ...] = ()) -> None:
        self.printed = printed
        self.blank = blank
        self.calls: list[list[int]] = []

    def __call__(self, lines: list[Any]) -> list[str]:
        self.calls.append([line.page_id for line in lines])
        return ["" if line.page_id in self.blank else self.printed for line in lines]


def test_sound_font_passes(fonts: types.ModuleType) -> None:
    lines = [_line(fonts, page, _TEXT) for page in range(9)]

    scores = fonts.score_fonts(lines, _Reader())

    assert scores == {_FONT: [1.0, 1.0, 1.0]}
    assert fonts.broken_pages(lines, scores, {}) == set()


def test_broken_font_names_its_pages_only(fonts: types.ModuleType) -> None:
    sound = [_line(fonts, page, _TEXT) for page in range(6)]
    broken = [_line(fonts, page, _shift(_TEXT), "Broken") for page in (2, 5)]
    lines = sound + broken

    scores = fonts.score_fonts(lines, _Reader())

    assert fonts.broken_pages(lines, scores, {}) == {2, 5}


def test_broken_font_names_the_pages_of_its_tables(fonts: types.ModuleType) -> None:
    lines = [
        _line(fonts, 1, _TEXT),
        _line(fonts, 2, _shift(_TEXT), "Broken"),
    ]
    tables = {3: {"Broken", _FONT}, 4: {_FONT}, 5: {"Unread"}, 6: set()}

    scores = fonts.score_fonts(lines, _Reader())

    assert fonts.broken_pages(lines, scores, tables) == {2, 3}


def test_empty_reading_takes_another_line(fonts: types.ModuleType) -> None:
    lines = [_line(fonts, page, _TEXT) for page in range(9)]
    reader = _Reader(blank=(4,))

    scores = fonts.score_fonts(lines, reader)

    assert reader.calls == [[4, 1, 7], [0]]
    assert scores == {_FONT: [1.0, 1.0, 1.0]}


def test_empty_readings_alone_reject_nothing(fonts: types.ModuleType) -> None:
    lines = [_line(fonts, page, _TEXT) for page in range(50)]
    reader = _Reader(printed="")

    scores = fonts.score_fonts(lines, reader)

    assert sum(len(call) for call in reader.calls) == fonts.MAX_READS
    assert scores == {_FONT: []}
    assert fonts.broken_pages(lines, scores, {}) == set()


def test_no_usable_line_reads_nothing(fonts: types.ModuleType) -> None:
    reader = _Reader()
    assert fonts.score_fonts([], reader) == {}
    assert reader.calls == []


@pytest.mark.parametrize(
    ("scores", "broken"),
    [
        ([], False),
        ([0.3], True),
        ([0.6], False),
        ([0.1, 1.0], False),
        ([0.1, 0.2, 1.0], True),
        ([0.1, 0.9, 1.0], False),
    ],
)
def test_verdict_of_a_font(
    fonts: types.ModuleType, scores: list[float], broken: bool
) -> None:
    assert fonts.is_broken(scores) is broken


def test_mixed_line_names_the_font_of_its_letters(engine: Loader) -> None:
    page = _Page(engine)
    page.line(("The angle ", _FONT), ("a", _SYMBOL), (" = 4 ", "Digits"))

    (line,) = page.mixed(_SYMBOL, "Digits", "Absent")

    assert (line.page_id, line.font, line.bbox) == (7, _SYMBOL, _BOX)
    assert line.text == "The angle a = 4"
    assert line.letters == 1


def test_mixed_line_of_two_fonts_stands_for_each(engine: Loader) -> None:
    page = _Page(engine)
    page.line(("The angle ", _FONT), ("a", _SYMBOL))
    assert [line.font for line in page.mixed(_SYMBOL, _FONT)] == [_FONT, _SYMBOL]


@pytest.mark.parametrize(
    ("name", "mixed", "output"),
    [
        ("Text", 1, True),
        ("PageHeader", 0, False),
        ("PageFooter", 0, False),
        ("Equation", 0, False),
        ("Picture", 0, False),
        ("Figure", 0, False),
        # A cell is too short to judge its font, but the output shows it.
        ("Table", 0, True),
        ("Form", 0, True),
        ("TableOfContents", 0, True),
    ],
)
def test_block_of_a_mixed_line(
    engine: Loader, name: str, mixed: int, output: bool
) -> None:
    page = _Page(engine)
    page.block(name, (0.0, 50.0, 600.0, 300.0))
    page.line(("The angle", _FONT), ("a", _SYMBOL), ("4", "Digits"))
    assert len(page.mixed(_SYMBOL)) == mixed
    assert page.in_output() == ({_FONT, _SYMBOL} if output else set())


def _mixed(
    fonts: types.ModuleType,
    page_id: int,
    *spans: tuple[str, str],
    font: str = _SYMBOL,
    top: float = 100.0,
) -> Any:
    text = "".join(text for _, text in spans)
    return fonts.MixedLine(page_id, font, text, (40.0, top, 400.0, top + 18), spans)


def _reads(*readings: str) -> Any:
    """Returns the readings in order, one for each line."""
    given = iter(readings)
    return lambda lines: [next(given) for _ in lines]


def test_greek_letter_that_the_layer_gives_as_latin(fonts: types.ModuleType) -> None:
    line = _mixed(fonts, 0, (_FONT, "The angle "), (_SYMBOL, "a"), (_FONT, " is small"))

    for reading in (f"The angle {_ALPHA} is small", r"The angle \(\alpha\) is small"):
        assert fonts.misread_fonts([line], _reads(reading)) == {_SYMBOL}


def test_greek_letter_that_the_layer_gives_right(fonts: types.ModuleType) -> None:
    line = _mixed(fonts, 0, (_FONT, "The angle "), (_SYMBOL, _ALPHA))
    assert fonts.misread_fonts([line], _reads(r"The angle \(\alpha\)")) == set()


def test_other_letters_of_the_line_do_not_count(fonts: types.ModuleType) -> None:
    line = _mixed(fonts, 0, (_FONT, _shift("The angle")), (_SYMBOL, "m"))
    assert fonts.misread_fonts([line], _reads("The angle m")) == set()


def test_half_of_the_letters_is_enough(fonts: types.ModuleType) -> None:
    lines = [_mixed(fonts, page, (_SYMBOL, "k")) for page in range(4)]
    assert fonts.misread_fonts(lines, _reads("k", "k", "x", "x")) == set()
    assert fonts.misread_fonts(lines, _reads("k", "x", "x", "x")) == {_SYMBOL}


def test_empty_reading_of_a_mixed_line_does_not_count(fonts: types.ModuleType) -> None:
    lines = [_mixed(fonts, page, (_SYMBOL, "k")) for page in range(3)]
    assert fonts.misread_fonts(lines, _reads("k", "", " ")) == set()
    assert fonts.misread_fonts(lines, _reads("", "", "")) == set()


def test_font_without_a_mixed_line_is_not_read(fonts: types.ModuleType) -> None:
    assert fonts.misread_fonts([], _reads()) == set()


def test_lines_of_the_most_letters_are_read(fonts: types.ModuleType) -> None:
    lines = [
        _mixed(fonts, page, (_SYMBOL, "k" * count), top=100.0 + 20 * count)
        for page in range(3)
        for count in (1, 3, 2)
    ]
    read: list[tuple[int, int]] = []

    def reader(batch: list[Any]) -> list[str]:
        read.extend((line.page_id, line.letters) for line in batch)
        return [line.text for line in batch]

    fonts.misread_fonts(lines, reader)

    assert read == [(1, 3), (0, 3), (2, 3), (1, 2), (0, 2)]


def test_line_with_letters_of_two_fonts_is_read_once(fonts: types.ModuleType) -> None:
    spans = ((_SYMBOL, "a"), ("Other", "k"))
    lines = [_mixed(fonts, 0, *spans, font=font) for font in (_SYMBOL, "Other")]
    # One reading serves both fonts: a second one would end the iterator.
    assert fonts.misread_fonts(lines, _reads(_ALPHA + "k")) == {_SYMBOL}


def _row(index: int) -> tuple[float, float, float, float]:
    return (40.0, 100.0 + 30 * index, 400.0, 118.0 + 30 * index)


def test_long_lines_of_a_scan_page_go_before_short_ones(engine: Loader) -> None:
    page = _Page(engine)
    texts = ["Fig. 14", f"{_TEXT} one", "7 .", f"{_TEXT} two", "1903", f"{_TEXT} six"]
    for index, text in enumerate(texts):
        page.line((text, _FONT), box=_row(index))

    assert page.of_scan() == [
        f"{_TEXT} two",
        f"{_TEXT} one",
        f"{_TEXT} six",
        "1903",
        "Fig. 14",
    ]


def test_line_of_two_fonts_judges_a_scan_page(engine: Loader) -> None:
    page = _Page(engine)
    page.line((_TEXT, _FONT), (" daily", "Other"))
    assert page.of_scan() == [f"{_TEXT} daily"]


@pytest.mark.parametrize(
    ("name", "count"),
    [("Text", 1), ("PageHeader", 1), ("Equation", 0), ("Picture", 0), ("Table", 0)],
)
def test_block_of_a_line_of_a_scan_page(engine: Loader, name: str, count: int) -> None:
    page = _Page(engine)
    page.block(name, (0.0, 50.0, 600.0, 300.0))
    page.line((_TEXT, _FONT))
    assert len(page.of_scan()) == count


def test_page_of_one_long_line_has_a_line_to_judge(engine: Loader) -> None:
    page = _Page(engine)
    page.line((_LONG_TEXT, _FONT))
    assert page.of_scan() == [_LONG_TEXT]
    assert page.usable() == []


def test_page_of_covered_lines_has_lines_to_judge(engine: Loader) -> None:
    page = _Page(engine)
    page.line(("Fig. 14", _FONT))
    page.line((_TEXT, _FONT), box=(40.0, 109.0, 400.0, 127.0))
    page.line(("7 .", _FONT), box=(40.0, 118.0, 400.0, 136.0))
    assert page.of_scan() == [_TEXT, "Fig. 14"]
    assert page.usable() == []


def test_long_and_covered_lines_go_last(engine: Loader) -> None:
    page = _Page(engine)
    page.line((_LONG_TEXT, _FONT), box=_row(0))
    page.line(("Fig. 14", _FONT), box=_row(1))
    page.line((_TEXT, _FONT), box=_row(2))
    page.line(("covered", _FONT), box=_row(4))
    page.line(("covering", _FONT), box=_row(4))
    assert page.of_scan() == [_TEXT, "Fig. 14", "covered", _LONG_TEXT, "covering"]


@pytest.mark.parametrize("tall_first", [True, False])
def test_copy_of_a_covered_line_has_no_vote(engine: Loader, tall_first: bool) -> None:
    page = _Page(engine)
    boxes = [(40.0, 100.0, 400.0, 136.0), (41.0, 101.0, 399.0, 119.0)]
    for box in boxes if tall_first else reversed(boxes):
        page.line((_TEXT, _FONT), box=box)
    page.line(("covered", _FONT), box=(40.0, 109.0, 400.0, 127.0))

    module = engine("marker.builders.layer_fonts")
    lines = module.scan_page_lines(page.page, page.lines)

    assert sorted(line.text for line in lines) == [_TEXT, "covered"]
    assert [line.bbox for line in lines if line.text == _TEXT] == [boxes[1]]


def test_vertical_long_line_judges_no_scan_page(engine: Loader) -> None:
    page = _Page(engine)
    page.line((_LONG_TEXT, _FONT), box=(40.0, 100.0, 58.0, 460.0))
    assert page.of_scan() == []


@pytest.mark.parametrize(
    "name", ["Picture", "Figure", "Table", "Form", "TableOfContents", "Equation"]
)
def test_long_and_covered_lines_of_a_block_stay_out(engine: Loader, name: str) -> None:
    page = _Page(engine)
    page.block(name, (0.0, 50.0, 600.0, 300.0))
    page.line((_LONG_TEXT, _FONT))
    page.line((_TEXT, _FONT))
    assert page.of_scan() == []


@pytest.mark.parametrize(
    ("usual", "blank", "read"),
    [
        (3, False, [3]),
        (2, False, [3]),
        (3, True, [3, 3, 1]),
        (12, True, [3, 3, 3]),
    ],
)
def test_long_lines_are_read_for_missing_scores_only(
    engine: Loader, fonts: types.ModuleType, usual: int, blank: bool, read: list[int]
) -> None:
    page = _Page(engine)
    for index in range(usual):
        page.line((f"{_TEXT} {index}", _FONT), box=_row(index))
    for index in range(4):
        page.line((f"{_LONG_TEXT} {index}", _FONT), box=_row(usual + index))
    calls: list[list[str]] = []

    def reader(lines: list[Any]) -> list[str]:
        calls.append([line.text for line in lines])
        return ["" if blank else line.text for line in lines]

    fonts.score_lines({7: fonts.scan_page_lines(page.page, page.lines)}, reader)

    assert [len(call) for call in calls] == read
    long = [text for call in calls for text in call if text.startswith(_LONG_TEXT)]
    assert len(long) == max(0, sum(read) - usual)


def test_each_page_has_its_own_scores(fonts: types.ModuleType) -> None:
    lines = {
        3: [_line(fonts, 3, _TEXT) for _ in range(5)],
        4: [_line(fonts, 4, _shift(_TEXT))],
        5: [_line(fonts, 5, _TEXT)],
        6: [],
    }

    scores = fonts.score_lines(lines, _Reader(blank=(5,)))

    assert scores[3] == [1.0, 1.0, 1.0]
    assert [page for page, own in scores.items() if fonts.is_misrecognized(own)] == [
        4,
        5,
        6,
    ]


@pytest.mark.parametrize(
    ("scores", "misrecognized"),
    [
        ([], True),
        ([0.79], True),
        ([0.8], False),
        ([0.2, 1.0], False),
        ([0.5, 0.7, 1.0], True),
        ([0.1, 0.9, 1.0], False),
    ],
)
def test_verdict_of_a_scan_page(
    fonts: types.ModuleType, scores: list[float], misrecognized: bool
) -> None:
    assert fonts.is_misrecognized(scores) is misrecognized
