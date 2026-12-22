"""The Xiaomi-OCR-0 predictor: prompts, crops, generation, and the tag stream."""

from __future__ import annotations

import contextlib
import sys
import types
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pytest
from PIL import Image

from ._helpers import Loader

_PROMPT_LENGTH = 3


@pytest.fixture
def xiaomi(engine: Loader) -> types.ModuleType:
    return engine("surya.recognition.xiaomi")


@pytest.fixture
def fake_torch(engine: Loader) -> Iterator[None]:
    # Not monkeypatch: its undo would run after `engine` restores the real
    # torch and remove it.
    torch = types.ModuleType("torch")
    torch.inference_mode = contextlib.nullcontext  # type: ignore[attr-defined]
    sys.modules["torch"] = torch
    try:
        yield
    finally:
        del sys.modules["torch"]


class _Inputs(dict[str, Any]):
    devices: list[str]

    def to(self, device: str) -> _Inputs:
        self.devices.append(device)
        return self


class _Tokenizer:
    """0 pads a finished read, 1 ends it."""

    pad_token_id = 0
    eos_token_id = 1


@dataclass
class _Processor:
    """Gives each message one id; the read of an id names its crop size."""

    batches: list[list[tuple[str, tuple[int, int]]]] = field(default_factory=list)
    crops: list[Image.Image] = field(default_factory=list)
    devices: list[str] = field(default_factory=list)
    tokenizer: _Tokenizer = field(default_factory=_Tokenizer)

    def apply_chat_template(self, messages: list[Any], **options: Any) -> _Inputs:
        assert options == {
            "add_generation_prompt": True,
            "tokenize": True,
            "return_dict": True,
            "return_tensors": "pt",
            "processor_kwargs": {"padding": True},
        }
        batch = []
        ids = []
        for message in messages:
            (turn,) = message
            assert turn["role"] == "user"
            image, prompt = turn["content"]
            assert image["type"] == "image"
            assert prompt["type"] == "text"
            batch.append((prompt["text"], image["image"].size))
            ids.append([0, 0, len(self.crops)])
            self.crops.append(image["image"])
        self.batches.append(batch)
        inputs = _Inputs(input_ids=np.array(ids))
        inputs.devices = self.devices
        return inputs

    def decode(self, row: Any, skip_special_tokens: bool) -> str:
        assert skip_special_tokens
        width, height = self.crops[int(row[0])].size
        return f"{width}x{height}"


@dataclass
class _Model:
    """Echoes the id of each message as its one new token."""

    calls: list[dict[str, Any]] = field(default_factory=list)

    def generate(self, input_ids: Any, **options: Any) -> Any:
        self.calls.append(options)
        return np.concatenate([input_ids, input_ids[:, -1:]], axis=1)


def _predictor(xiaomi: types.ModuleType) -> tuple[Any, _Model, _Processor]:
    model, processor = _Model(), _Processor()
    return xiaomi.XiaomiRecognitionPredictor(model, processor, "cpu"), model, processor


def _box(x0: int, y0: int, x1: int, y1: int) -> list[list[int]]:
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


def test_polygons_take_the_text_prompt(
    xiaomi: types.ModuleType, fake_torch: None
) -> None:
    predictor, _model, processor = _predictor(xiaomi)
    page = Image.new("RGB", (400, 300), "white")

    predictor([page], polygons=[[_box(10, 10, 210, 60)]])

    assert processor.batches == [[(xiaomi.PROMPTS["text"], (200, 50))]]
    assert processor.devices == ["cpu"]


def test_boxes_take_the_formula_prompt(
    xiaomi: types.ModuleType, fake_torch: None
) -> None:
    predictor, _model, processor = _predictor(xiaomi)
    page = Image.new("RGB", (400, 300), "white")

    predictor([page], bboxes=[[[10.0, 20.0, 110.0, 70.0]]])

    assert processor.batches == [[(xiaomi.PROMPTS["formula"], (100, 50))]]


def test_reads_keep_the_order_of_the_polygons(
    xiaomi: types.ModuleType, fake_torch: None
) -> None:
    predictor, _model, processor = _predictor(xiaomi)
    pages = [Image.new("L", (400, 300), "white"), Image.new("RGB", (500, 600))]
    polygons = [
        [_box(0, 0, 300, 100), _box(0, 100, 50, 140)],
        [_box(10, 10, 110, 60)],
    ]

    results = predictor(pages, polygons=polygons, recognition_batch_size=2)

    assert [[line.text for line in result.text_lines] for result in results] == [
        ["300x100", "50x40"],
        ["100x50"],
    ]
    assert [result.image_bbox for result in results] == [
        [0, 0, 400, 300],
        [0, 0, 500, 600],
    ]
    line = results[0].text_lines[1]
    assert line.polygon == _box(0, 100, 50, 140)
    assert line.chars == []
    # The smallest crops go first, two to a batch.
    assert [[size for _, size in batch] for batch in processor.batches] == [
        [(50, 40), (100, 50)],
        [(300, 100)],
    ]


def test_batch_size_defaults_to_eight(
    xiaomi: types.ModuleType, fake_torch: None
) -> None:
    predictor, _model, processor = _predictor(xiaomi)
    page = Image.new("RGB", (400, 300), "white")
    polygons = [[_box(0, 10 * i, 100 + i, 10 * i + 40) for i in range(10)]]

    predictor([page], polygons=polygons)

    assert [len(batch) for batch in processor.batches] == [8, 2]


@pytest.mark.parametrize(("max_tokens", "limit"), [(None, 768), (2048, 768), (40, 40)])
def test_generation_is_greedy_with_cache_and_a_token_limit(
    xiaomi: types.ModuleType, fake_torch: None, max_tokens: int | None, limit: int
) -> None:
    predictor, model, _processor = _predictor(xiaomi)
    page = Image.new("RGB", (400, 300), "white")

    predictor([page], polygons=[[_box(0, 0, 100, 50)]], max_tokens=max_tokens)

    assert model.calls == [
        {
            "max_new_tokens": limit,
            "do_sample": False,
            "use_cache": True,
        }
    ]


def test_no_polygons_reads_nothing(xiaomi: types.ModuleType, fake_torch: None) -> None:
    predictor, model, _processor = _predictor(xiaomi)
    page = Image.new("RGB", (400, 300), "white")

    results = predictor([page], polygons=[[]])

    assert results[0].text_lines == []
    assert model.calls == []


def test_call_without_boxes_is_an_error(xiaomi: types.ModuleType) -> None:
    predictor, _model, _processor = _predictor(xiaomi)
    with pytest.raises(ValueError, match="boxes or polygons"):
        predictor([Image.new("RGB", (40, 40))])


def test_thin_crop_gets_a_white_margin(xiaomi: types.ModuleType) -> None:
    page = Image.new("RGB", (400, 300), "black")

    piece, box = xiaomi.crop(page, _box(10, 10, 110, 22))

    assert piece.size == (100, 32)
    assert piece.getpixel((5, 5)) == (0, 0, 0)
    assert piece.getpixel((5, 20)) == (255, 255, 255)
    assert box == _box(10, 10, 110, 22)


def test_crop_stays_inside_the_image(xiaomi: types.ModuleType) -> None:
    page = Image.new("RGB", (400, 300), "white")

    piece, box = xiaomi.crop(page, _box(-20, 250, 450, 330))

    assert piece.size == (400, 50)
    assert box == _box(0, 250, 400, 300)


def test_crop_whitens_outside_a_slanted_polygon(xiaomi: types.ModuleType) -> None:
    page = Image.new("RGB", (100, 100), "black")

    piece, box = xiaomi.crop(page, [[10, 10], [90, 10], [90, 50], [10, 90]])

    assert box == _box(10, 10, 90, 90)
    assert piece.getpixel((5, 5)) == (0, 0, 0)
    assert piece.getpixel((75, 70)) == (255, 255, 255)


def test_crop_outside_the_image_keeps_one_pixel(xiaomi: types.ModuleType) -> None:
    page = Image.new("RGB", (400, 300), "white")

    _piece, box = xiaomi.crop(page, _box(500, 10, 520, 40))

    assert box == _box(399, 10, 400, 40)


@pytest.mark.parametrize(
    ("device", "capability", "name"),
    [
        ("cpu", None, "float32"),
        ("cuda", (7, 5), "float16"),
        ("cuda:1", (8, 6), "bfloat16"),
        ("cuda", (9, 0), "bfloat16"),
    ],
)
def test_precision_follows_compute_capability(
    xiaomi: types.ModuleType,
    device: str,
    capability: tuple[int, int] | None,
    name: str,
) -> None:
    assert xiaomi.dtype_name(device, capability) == name


@pytest.mark.parametrize(
    ("read", "task", "html"),
    [
        ("E = mc^2", "formula", '<math display="block">E=mc^2</math>'),
        ("Let $x _ {k}$ go", "text", "Let <math>x_{k}</math> go"),
        ("$$a+b$$", "formula", '<math display="block">a+b</math>'),
        ("Sum \\[ a+b \\] end", "text", 'Sum <math display="block">a+b</math> end'),
        (
            "Let $x+1$ and \\(y^2\\).",
            "text",
            "Let <math>x+1</math> and <math>y^2</math>.",
        ),
        ("## Setup\nPress **Start** now", "text", "Setup<br>Press <b>Start</b> now"),
        ("Cost $5 and $6", "text", "Cost $5 and $6"),
        ("**Use $x+1$ here**", "text", "<b>Use <math>x+1</math> here</b>"),
        ("  ", "formula", ""),
        ("plain words", "text", "plain words"),
    ],
)
def test_model_output_becomes_surya_tags(
    xiaomi: types.ModuleType, read: str, task: str, html: str
) -> None:
    assert xiaomi.vlm_to_html(read, task) == html


@pytest.mark.parametrize(
    ("read", "html"),
    [
        ("density 900 kg/m \\( ^{3} \\) , then", "density 900 kg/m<sup>3</sup> , then"),
        ("rate 5 s$^{-1}$ and 2 s $^2$", "rate 5 s<sup>-1</sup> and 2 s<sup>2</sup>"),
        ("Ann Lee ${}^{a}$", "Ann Lee<sup>a</sup>"),
        ("as follows. \\(^{2)}\\) Next", "as follows.<sup>2)</sup> Next"),
        ("**Ann Lee** $^{1}$", "<b>Ann Lee</b><sup>1</sup>"),
        ("\\(^{1}\\)First note", "<math>^{1}</math>First note"),
        ("end\n$^{2}$ Second note", "end<br><math>^{2}</math> Second note"),
        ("at 25$^{\\circ}$C", "at 25<math>^{\\circ}</math>C"),
        ("$x$ $^{2}$", "<math>x</math> <math>^{2}</math>"),
        ("a $^{x_1}$", "a <math>^{x_1}</math>"),
        ("a $^{ }$", "a <math>^{}</math>"),
    ],
)
def test_lone_superscript_joins_the_word_on_its_left(
    xiaomi: types.ModuleType, read: str, html: str
) -> None:
    assert xiaomi.vlm_to_html(read, "text") == html


def test_lone_superscript_of_a_formula_read_stays_math(
    xiaomi: types.ModuleType,
) -> None:
    assert xiaomi.vlm_to_html("a \\(^{2}\\)", "formula") == "a <math>^{2}</math>"


@pytest.mark.parametrize(
    ("read", "html"),
    [
        ("<fcel>10.5<fcel>12.0<nl>", "10.5 12.0"),
        ("<ecel><fcel>Total<lcel><l", "Total"),
        ("Total <ecel>\n<nl> 7", "Total 7"),
        ("<ecel><nl>", ""),
        ("x <l", "x <l"),
    ],
)
def test_table_tags_leave_a_text_read(
    xiaomi: types.ModuleType, read: str, html: str
) -> None:
    assert xiaomi.vlm_to_html(read, "text") == html


def test_bold_markers_inside_math_stay_math(xiaomi: types.ModuleType) -> None:
    read = "Range [\\(\\psi^{**}\\)... \\(\\phi^{**}\\)] and **bold**"

    assert xiaomi.vlm_to_html(read, "text") == (
        "Range [<math>\\psi^{**}</math>... <math>\\phi^{**}</math>] and <b>bold</b>"
    )


@pytest.mark.parametrize(
    ("math", "compact"),
    [
        ("x _ {k} ^ {2}", "x_{k}^{2}"),
        ("2 4 7 + 1 . 5", "247+1.5"),
        ("\\alpha _ {k} + \\frac {1}{2}", "\\alpha_{k}+\\frac{1}{2}"),
        ("\\cdot x \\cdot 2", "\\cdot x\\cdot2"),
        ("\\sin \\theta", "\\sin\\theta"),
        ("a \\ b \\, c", "a\\ b\\,c"),
        ("\\text { if } x", "\\text{ if }x"),
        ("\\text {a {b c} d} e", "\\text{a {b c} d}e"),
        ("\\mathrm {k g} / m", "\\mathrm{k g}/m"),
        ("\\operatorname* {arg max} _ {x}", "\\operatorname*{arg max}_{x}"),
        ("a = b \\tag {1 a}", "a=b\\tag{1 a}"),
        ("a = b \\tag* {(i)}", "a=b\\tag*{(i)}"),
        ("a \\\\ [ x ^ {2} < 1 ]", "a\\\\ [x^{2}<1]"),
        ("a \\\\ b", "a\\\\b"),
        ("k _ {d} (9)", "k_{d} (9)"),
        ("x = 1 \\quad ( 3 . 2 a )", "x=1\\quad (3.2a)"),
        ("f (x)", "f(x)"),
        ("[ x ^ {2} < a ^ {2} ]", "[x^{2}< a^{2}]"),
        ("0<x<1", "0< x<1"),
        ("a < 1", "a<1"),
        ("\\text {open", "\\text{open"),
        ("x \\fbox { a b } y", "x\\fbox{ a b }y"),
        ("x \\verb|a b| y", "x\\verb|a b|y"),
        ("  ", ""),
    ],
)
def test_compact_latex_drops_the_spaces_between_tokens(
    xiaomi: types.ModuleType, math: str, compact: str
) -> None:
    assert xiaomi.compact_latex(math) == compact


def test_compact_latex_keeps_the_breaks_of_a_word_outside_ascii(
    xiaomi: types.ModuleType,
) -> None:
    word = chr(0x0434) + chr(0x0430)

    assert (
        xiaomi.compact_latex(f"{word} b ^ {{2}} {word} ,") == f"{word} b^{{2}}{word},"
    )


def _raw(engine: Loader, *reads: str) -> Any:
    schema = engine("surya.recognition.schema")
    lines = [
        schema.TextLine(text=read, polygon=_box(5, 5, 85, 45), chars=[], confidence=1)
        for read in reads
    ]
    return schema.OCRResult(text_lines=lines, image_bbox=[0, 0, 100, 50])


def test_tag_stream_gives_one_char_per_character_and_tag(
    xiaomi: types.ModuleType, engine: Loader
) -> None:
    raw = _raw(engine, "A **b**\n$x^2$")

    (result,) = xiaomi.to_tag_stream([raw], "text")

    (line,) = result.text_lines
    assert line.text == "A <b>b</b><br><math>x^2</math>"
    assert [char.text for char in line.chars] == [
        "A",
        " ",
        "<b>",
        "b",
        "</b>",
        "<br>",
        "<math>",
        "x",
        "^",
        "2",
        "</math>",
    ]
    assert [char.bbox_valid for char in line.chars] == [
        True,
        True,
        False,
        True,
        False,
        False,
        False,
        True,
        True,
        True,
        False,
    ]
    assert {tuple(map(tuple, char.polygon)) for char in line.chars} == {
        ((5, 5), (85, 5), (85, 45), (5, 45))
    }
    assert line.polygon == _box(5, 5, 85, 45)
    assert result.image_bbox == [0, 0, 100, 50]


def test_tag_stream_keeps_a_superscript_tag_as_one_char(
    xiaomi: types.ModuleType, engine: Loader
) -> None:
    (result,) = xiaomi.to_tag_stream([_raw(engine, "m $^{2}$")], "text")

    (line,) = result.text_lines
    assert line.text == "m<sup>2</sup>"
    assert [char.text for char in line.chars] == ["m", "<sup>", "2", "</sup>"]
    assert [char.bbox_valid for char in line.chars] == [True, False, True, False]


def test_tag_stream_chars_own_their_boxes(
    xiaomi: types.ModuleType, engine: Loader
) -> None:
    (result,) = xiaomi.to_tag_stream([_raw(engine, "ab")], "text")

    first, second = result.text_lines[0].chars
    first.polygon[0][0] = 0

    assert second.polygon[0][0] == 5
    assert result.text_lines[0].polygon[0][0] == 5


def test_tag_stream_reads_a_bare_formula_as_display_math(
    xiaomi: types.ModuleType, engine: Loader
) -> None:
    raw = _raw(engine, "\\frac{a}{b}", "x")

    (result,) = xiaomi.to_tag_stream([raw], "formula")

    assert [line.text for line in result.text_lines] == [
        '<math display="block">\\frac{a}{b}</math>',
        '<math display="block">x</math>',
    ]


def test_tag_stream_unwraps_a_short_inline_read_without_math(
    xiaomi: types.ModuleType, engine: Loader
) -> None:
    raw = _raw(engine, "$x$", "$x+1$")

    (result,) = xiaomi.to_tag_stream([raw], "text")

    assert [line.text for line in result.text_lines] == ["x", "<math>x+1</math>"]


def test_tag_stream_drops_the_filtered_tags(
    xiaomi: types.ModuleType, engine: Loader
) -> None:
    raw = _raw(engine, "**12**\nkg")

    (result,) = xiaomi.to_tag_stream([raw], "text", filter_tag_list=["b"])

    assert result.text_lines[0].text == "12<br>kg"


@pytest.mark.parametrize(
    ("read", "at_limit", "kept"),
    [
        ("Paid to: " + "North Bay Ltd, " * 12, False, "Paid to: North Bay Ltd,"),
        ("Sum 12 " + "ab-cd-ef-gh-ij " * 5, True, "Sum 12 ab-cd-ef-gh-ij"),
        ("Sum 12 " + "ab-cd-ef-gh-ij " * 5 + "ab-c", True, "Sum 12 ab-cd-ef-gh-ij"),
        ("See note " + "." * 90, True, "See note ."),
        ("<fcel>Total" + "<lcel>" * 30 + "<l>", False, "<fcel>Total<lcel>"),
        ("Total 1" + "1" * 80 + " units", False, "Total 1 units"),
    ],
)
def test_find_loop_keeps_one_copy_of_the_loop(
    xiaomi: types.ModuleType, read: str, at_limit: bool, kept: str
) -> None:
    loop = xiaomi.find_loop(read, at_limit)

    assert loop is not None
    assert loop.kept == kept
    assert read.startswith(loop.kept[: loop.start])


def test_find_loop_drops_the_later_copies_of_a_line_that_fills_the_read(
    xiaomi: types.ModuleType,
) -> None:
    line = "Annual revenue in thousands"
    read = "\n".join([line] * 4 + ["Note 3"] + [line] * 5)

    loop = xiaomi.find_loop(read, at_limit=False)

    assert loop is not None
    assert loop.kept == f"{line}\nNote 3"
    assert loop.start == len(line)


def test_find_loop_keeps_the_first_whole_copy_of_a_line(
    xiaomi: types.ModuleType,
) -> None:
    read = "\n".join(["11,000", *["1,000"] * 9])

    loop = xiaomi.find_loop(read, at_limit=True)

    assert loop is not None
    assert loop.kept == "11,000\n1,000"


@pytest.mark.parametrize(
    ("read", "at_limit"),
    [
        ("1 1 1 1 1 1 1 1 1", True),
        ("Paid to: " + "North Bay Ltd, " * 5, False),
        ("Sum 12 " + "ab-cd-ef-gh-ij " * 5, False),
        ("Chapter 2 " + "." * 90 + " 17", True),
        ("See note " + "." * 90, False),
        ("\n".join(["4,500"] * 10), False),
        ("Rule " + "_" * 80 + " end", False),
    ],
)
def test_find_loop_leaves_a_correct_repeat(
    xiaomi: types.ModuleType, read: str, at_limit: bool
) -> None:
    assert xiaomi.find_loop(read, at_limit) is None


@pytest.mark.parametrize(
    ("second", "second_at_limit", "settled"),
    [
        (
            "Paid to: North Bay Ltd, East Pier Co.",
            False,
            "Paid to: North Bay Ltd, East Pier Co.",
        ),
        ("Paid by: North Bay Ltd, East Pier Co.", False, "Paid to: North Bay Ltd,"),
        ("Paid to: North Bay Ltd, " + "Pier, " * 30, False, "Paid to: North Bay Ltd,"),
        ("Paid to: North Bay Ltd, East", True, "Paid to: North Bay Ltd,"),
    ],
)
def test_settle_loop_takes_the_second_read_only_after_the_loop(
    xiaomi: types.ModuleType, second: str, second_at_limit: bool, settled: str
) -> None:
    first = "Paid to: " + "North Bay Ltd, " * 12
    loop = xiaomi.find_loop(first, at_limit=False)

    assert xiaomi.settle_loop(first, loop, second, second_at_limit) == settled


def test_find_loop_leaves_the_text_after_a_repeated_tail(
    xiaomi: types.ModuleType,
) -> None:
    read = "Paid to: " + "North Bay Ltd, " * 12 + "Total: 7"

    assert xiaomi.find_loop(read, at_limit=False) is None


def test_find_loop_finds_a_line_loop_over_crlf_breaks(
    xiaomi: types.ModuleType,
) -> None:
    line = "Annual revenue in thousands"
    read = "\r\n".join([line] * 4 + ["Note 3"] + [line] * 5)

    loop = xiaomi.find_loop(read, at_limit=False)

    assert loop is not None
    assert loop.start == len(line) + 1


def test_settle_loop_keeps_the_text_after_a_run_in_the_block(
    xiaomi: types.ModuleType,
) -> None:
    first = "Code " + "A" * 70 + "; total is 123."
    loop = xiaomi.find_loop(first, at_limit=False)

    assert loop is not None
    assert xiaomi.settle_loop(first, loop, "Code A; total", False) == loop.kept
    assert xiaomi.settle_loop(first, loop, "Code A; total is 123.", False) == (
        "Code A; total is 123."
    )


def test_settle_loop_keeps_a_read_that_the_second_read_repeats(
    xiaomi: types.ModuleType,
) -> None:
    first = "Mask " + "0" * 64
    loop = xiaomi.find_loop(first, at_limit=False)

    assert loop is not None
    assert xiaomi.settle_loop(first, loop, first, False) == first


@dataclass
class _ScriptedProcessor(_Processor):
    """Decodes the tokens of a read; pad and end tokens write nothing."""

    def decode(self, row: Any, skip_special_tokens: bool) -> str:
        assert skip_special_tokens
        return "".join(chr(token) for token in row if token > 1)


@dataclass
class _ScriptedModel:
    """Writes the read of a crop by its width; with a penalty, its retry."""

    processor: _ScriptedProcessor
    reads: dict[int, str]
    retries: dict[int, str]
    calls: list[dict[str, Any]] = field(default_factory=list)

    def generate(self, input_ids: Any, **options: Any) -> Any:
        self.calls.append(options)
        source = self.retries if "repetition_penalty" in options else self.reads
        crops = self.processor.crops
        texts = [source[crops[int(row[-1])].width] for row in input_ids]
        width = max(len(text) for text in texts) + 1
        rows = [[ord(char) for char in text] + [1] for text in texts]
        new = np.array([row + [0] * (width - len(row)) for row in rows])
        return np.concatenate([input_ids, new], axis=1)


def test_a_looped_read_is_read_again_with_a_penalty(
    xiaomi: types.ModuleType, fake_torch: None
) -> None:
    looped = "Paid to: " + "North Bay Ltd, " * 12
    processor = _ScriptedProcessor()
    model = _ScriptedModel(
        processor,
        reads={100: "Plain line", 110: looped, 120: "Other line"},
        retries={110: "Paid to: North Bay Ltd, East Pier Co."},
    )
    predictor = xiaomi.XiaomiRecognitionPredictor(model, processor, "cpu")
    page = Image.new("RGB", (400, 300), "white")
    polygons = [[_box(0, 0, 100, 40), _box(0, 50, 110, 90), _box(0, 100, 120, 140)]]

    results = predictor([page], polygons=polygons, recognition_batch_size=8)

    assert [line.text for line in results[0].text_lines] == [
        "Plain line",
        "Paid to: North Bay Ltd, East Pier Co.",
        "Other line",
    ]
    first, retry = model.calls
    assert "repetition_penalty" not in first
    assert retry["repetition_penalty"] == xiaomi.RETRY_REPETITION_PENALTY


def test_a_read_at_the_limit_needs_fewer_repeats_for_a_loop(
    xiaomi: types.ModuleType, fake_torch: None
) -> None:
    looped = "Sum 12 " + "ab-cd-ef-gh-ij " * 5
    processor = _ScriptedProcessor()
    model = _ScriptedModel(processor, reads={100: looped}, retries={100: "Sum 12 ab"})
    predictor = xiaomi.XiaomiRecognitionPredictor(model, processor, "cpu")
    page = Image.new("RGB", (400, 300), "white")
    polygon = [[_box(0, 0, 100, 40)]]

    cut = predictor([page], polygons=polygon, max_tokens=len(looped))
    ended = predictor([page], polygons=polygon, max_tokens=len(looped) + 1)

    assert cut[0].text_lines[0].text == "Sum 12 ab-cd-ef-gh-ij"
    assert ended[0].text_lines[0].text == looped
    assert len(model.calls) == 3


def test_a_read_that_ends_at_the_limit_is_cut(
    xiaomi: types.ModuleType, fake_torch: None
) -> None:
    looped = "Paid to: " + "North Bay Ltd, " * 12
    long = "The invented report opens with a sentence longer than the limit"
    processor = _ScriptedProcessor()
    model = _ScriptedModel(
        processor,
        reads={100: "Plain line", 110: long, 120: looped, 130: looped},
        retries={120: "Paid to: North Bay Ltd, East Pier Co.", 130: long},
    )
    predictor = xiaomi.XiaomiRecognitionPredictor(model, processor, "cpu")
    page = Image.new("RGB", (400, 300), "white")
    polygons = [[_box(0, y, 100 + y, y + 9) for y in (0, 10, 20, 30)]]

    raw = predictor([page], polygons=polygons, max_tokens=50)

    lines = xiaomi.to_tag_stream(raw, xiaomi.TEXT_TASK)[0].text_lines
    assert [line.cut for line in lines] == [False, True, False, True]
