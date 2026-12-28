"""Text and formula reading with Xiaomi-OCR-0, a vision-language model.

`XiaomiRecognitionPredictor` reads the polygons or the boxes of page images.
It crops each one and reads the crop whole with the prompt of its task: boxes
take the formula prompt, polygons take the text prompt. It returns the raw
text of the model, one `TextLine` per crop, so that a record of the model
dictionary holds the model output itself. `to_tag_stream` then turns that
Markdown with LaTeX into the tag stream of surya: `<math>`, `<b>`, `<br>`, and
one character per text character, each with the box of its crop. The model
spaces every LaTeX token apart (`x _ {k}`, `1 2`); the stream drops those
spaces. A text read also loses the cell tags of the table task of the model
(`<fcel>`), and an inline formula of a plain superscript alone (`kg/m $^{3}$`)
becomes `<sup>` on the word to its left, as surya writes it. A read caught in a
loop is read again.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from raw2md_engine.surya.recognition.graph import GraphDecoder
from raw2md_engine.surya.recognition.schema import OCRResult, TextChar, TextLine
from raw2md_engine.surya.recognition.util import (
    clean_math_tags,
    filter_blacklist_tags,
    unwrap_math,
)

# The checkpoint folder under the weights folder of the engine.
CHECKPOINT = "text_recognition/xiaomi-ocr-0-2026_10_29"

TEXT_TASK = "text"
FORMULA_TASK = "formula"
PROMPTS = {
    TEXT_TASK: "Extract the text in the image.",
    FORMULA_TASK: (
        "Identify the formula in the image and represent it using LATEX format."
    ),
}
# A smaller limit of the caller holds, such as the limit of a short line.
MAX_NEW_TOKENS = 768
# A loop: the end of a read repeats one piece, or one line fills the read, or
# one letter or digit runs on. The thresholds suit the token limit above; a
# correct repeat, such as a row of equal values or a dot leader, stays below
# them. A read cut at the limit needs fewer repeats.
LOOP_MAX_UNIT = 200
LOOP_REPEATS = 8
LOOP_CHARS = 128
LIMIT_LOOP_REPEATS = 4
LIMIT_LOOP_CHARS = 64
LOOP_LINE_SHARE = 0.8
LOOP_RUN = 64
# A read caught in a loop is read again with this penalty on the tokens that
# the prompt and the read already hold.
RETRY_REPETITION_PENALTY = 1.1
# The vision encoder merges 2 x 2 patches of 16 px; a thinner crop gets a
# white margin up to one merged patch.
MIN_SIDE = 32
# Eight blocks a batch read fastest on 24 GB cards. A 4 GB card reads faster
# at batch 1, the only size that the graph decoder takes.
DEFAULT_BATCH_SIZE = 8

_DELIMITED_MATH = re.compile(
    r"\\\[(?P<d1>.+?)\\\]|\$\$(?P<d2>.+?)\$\$|\\\((?P<i1>.+?)\\\)"
    r"|(?<![\\$])\$(?P<i2>[^\s$](?:[^$\n]*[^\s$\\])?)\$(?!\$)",
    re.DOTALL,
)
_HEADING_MARK = re.compile(r"^#{1,6}[ \t]+", re.MULTILINE)
_BOLD = re.compile(r"\*\*(?=\S)([^*\n]+?)(?<=\S)\*\*")
_TAG = re.compile(
    r"(<math display=\"block\">|<math>|</math>|<b>|</b>|<br>|<sup>|</sup>)"
)
# The cell tags of the table task of the model; a run of them parts two values.
_TABLE_TAGS = re.compile(
    r"(?:\s*</?(?:fcel|ecel|lcel|ucel|xcel|nl|ched|rhed|srow)>)+\s*"
)
# A tag cut short at the end of a read that holds cell tags, as in `<l`.
_TABLE_TAG_STUB = re.compile(r"\s*</?[a-z]{0,3}>?$")
# An inline formula of one superscript of plain text: digits, letters, signs.
_LONE_SUPERSCRIPT = re.compile(
    r"\s*(?:\{\s*\}\s*)?\^\s*(?:\{\s*([^\s{}\\$^_<>&](?:[^{}\\$^_<>&]*[^\s{}\\$^_<>&])?)\s*\}"
    r"|([^\s{}\\$^_<>&]))\s*"
)

_CONTROL_WORD = re.compile(r"\\[A-Za-z]+")
# Commands whose braced argument stays as read: a text argument prints its
# spaces, and an upright name keeps the words of the source apart.
_TEXT_COMMANDS = frozenset(
    {
        "text",
        "textrm",
        "textit",
        "textbf",
        "textsf",
        "texttt",
        "textup",
        "textnormal",
        "mbox",
        "hbox",
        "fbox",
        "framebox",
        "makebox",
        "mathrm",
        "operatorname",
        "tag",
    }
)
# An equation number held off the formula by a plain space: the space is all
# that tells it from a factor, as in `f (9)` against `f(9)`.
_SPACED_NUMBER = re.compile(
    r"(?<=\S)\s+(\(\s*[A-Za-z]{0,2}\s*\d[\d.\s]*[a-z]?\s*\))\s*$"
)
_WORD_CHAR = re.compile(r"[^\W_]")
_CHAR_RUN = re.compile(rf"([^\W_])\1{{{LOOP_RUN - 1},}}")


def dtype_name(device: str, capability: tuple[int, int] | None) -> str:
    """The precision of the model: BF16 needs compute capability 8 or more."""
    if not device.startswith("cuda") or capability is None:
        return "float32"
    return "bfloat16" if capability[0] >= 8 else "float16"


def vlm_to_html(text: str, task: str) -> str:
    """The model output as surya tags: math spans, bold, and line breaks.

    A formula read without delimiters is one display formula.
    """
    text = strip_table_tags(text).strip()
    if task == FORMULA_TASK and not _DELIMITED_MATH.search(text):
        return f'<math display="block">{compact_latex(text)}</math>' if text else ""
    # Bold goes first: its markers may enclose a math span. A marker inside a
    # span is math, as in `\psi^{**}`.
    spans = [match.span() for match in _DELIMITED_MATH.finditer(text)]
    text = _BOLD.sub(lambda bold: _bold_to_html(bold, spans), text)
    parts: list[str] = []
    last = 0
    for match in _DELIMITED_MATH.finditer(text):
        parts.append(_prose_to_html(text[last : match.start()]))
        display = match.group("d1") or match.group("d2")
        if display is not None:
            parts.append(f'<math display="block">{compact_latex(display)}</math>')
        else:
            inline = match.group("i1") or match.group("i2")
            parts.append(_inline_to_html(inline, task, parts))
        last = match.end()
    parts.append(_prose_to_html(text[last:]))
    return "".join(parts)


def strip_table_tags(text: str) -> str:
    """The read without the cell tags of the table task; a space parts the values."""
    if not _TABLE_TAGS.search(text):
        return text
    return _TABLE_TAG_STUB.sub("", _TABLE_TAGS.sub(" ", text).strip())


def _inline_to_html(inline: str, task: str, parts: list[str]) -> str:
    """An inline formula; a lone superscript after a word becomes `<sup>`.

    The superscript joins the text to its left in `parts`. After a formula it
    stays math, as notation of that formula. At the start of a line it stays
    math too: the engine wraps the opening signs of a footnote in its own
    `<sup>`, which would split a tag there.
    """
    superscript = _LONE_SUPERSCRIPT.fullmatch(inline)
    left = parts[-1].rstrip(" \t") if parts else ""
    if task != TEXT_TASK or superscript is None or not left or left.endswith("<br>"):
        return f"<math>{compact_latex(inline)}</math>"
    parts[-1] = left
    return f"<sup>{superscript.group(1) or superscript.group(2)}</sup>"


def _bold_to_html(bold: re.Match[str], spans: list[tuple[int, int]]) -> str:
    start, end = bold.span()
    if any(s < start < e or s < end < e for s, e in spans):
        return bold.group()
    return f"<b>{bold.group(1)}</b>"


def compact_latex(math: str) -> str:
    """The formula without the spaces that the model puts between its tokens.

    Math mode ignores a space, so the formula renders the same. A space stays
    where it ends a control word before a letter, after `\\\\` before `[` or
    `*` (it keeps them from becoming an option), next to a letter outside
    ASCII, and before a trailing equation number; a text argument stays as
    read. `<` before a letter gets a space, so the engine does not take `<x`
    for an HTML tag.
    """
    number = _SPACED_NUMBER.search(math)
    if number is not None:
        return f"{_compact(math[: number.start()])} {_compact(number.group(1))}"
    return _compact(math)


def _compact(math: str) -> str:
    out: list[str] = []
    i = 0
    while i < len(math):
        char = math[i]
        if char.isspace():
            while i < len(math) and math[i].isspace():
                i += 1
            if out and i < len(math) and _space_needed(out[-1], math[i]):
                out.append(" ")
            continue
        if char != "\\":
            out.append(char)
            i += 1
            if char == "<" and i < len(math) and _space_needed(char, math[i]):
                out.append(" ")
            continue
        word = _CONTROL_WORD.match(math, i)
        if word is None:
            out.append(math[i : i + 2])
            i += 2
            continue
        out.append(word.group())
        i = word.end()
        if word.group()[1:] in _TEXT_COMMANDS:
            i = _copy_argument(math, i, out)
        elif word.group() == "\\verb":
            i = _copy_verb(math, i, out)
    return "".join(out)


def _copy_verb(math: str, start: int, out: list[str]) -> int:
    """Copy the literal of `\\verb` at `start`, from its delimiter to the next.

    Returns the index after it; with no closing delimiter, `start`.
    """
    i = start + 1 if math.startswith("*", start) else start
    if i >= len(math) or math[i].isspace() or math[i].isalpha():
        return start
    end = math.find(math[i], i + 1)
    if end < 0:
        return start
    out.append(math[start : end + 1])
    return end + 1


def _space_needed(before: str, after: str) -> bool:
    if before == "\\\\":
        return after in "[*"
    if before == "<":
        return after.isalpha() or after in "/!"
    if not after.isalpha():
        return False
    if _CONTROL_WORD.fullmatch(before) is not None:
        return True
    # Words of a script outside ASCII in math are prose; they keep their breaks.
    return before.isalpha() and not (before.isascii() and after.isascii())


def _copy_argument(math: str, start: int, out: list[str]) -> int:
    """Copy the braced argument at `start`, past spaces and a star, as read.

    Returns the index after it; with no braced argument there, `start`.
    """
    i = start
    while i < len(math) and math[i].isspace():
        i += 1
    star = i < len(math) and math[i] == "*"
    if star:
        i += 1
        while i < len(math) and math[i].isspace():
            i += 1
    if i >= len(math) or math[i] != "{":
        return start
    depth = 0
    end = i
    while end < len(math):
        if math[end] == "\\":
            end += 2
            continue
        if math[end] == "{":
            depth += 1
        elif math[end] == "}":
            depth -= 1
            if depth == 0:
                break
        end += 1
    out.append(("*" if star else "") + math[i : end + 1])
    return end + 1


def _prose_to_html(text: str) -> str:
    text = _HEADING_MARK.sub("", text)
    return text.replace("\r\n", "\n").replace("\n", "<br>")


def html_to_chars(html: str, polygon: list[list[float]]) -> list[TextChar]:
    """One `TextChar` per tag and per character; each carries the crop box."""
    chars = []
    for piece in _TAG.split(html):
        if not piece:
            continue
        if _TAG.fullmatch(piece):
            chars.append(
                TextChar(
                    text=piece, polygon=_copy(polygon), confidence=1, bbox_valid=False
                )
            )
            continue
        chars.extend(
            TextChar(text=char, polygon=_copy(polygon), confidence=1, bbox_valid=True)
            for char in piece
        )
    return chars


def _copy(polygon: list[list[float]]) -> list[list[float]]:
    # A box edit of the engine changes a polygon in place.
    return [list(point) for point in polygon]


def to_tag_stream(
    results: list[OCRResult], task: str, filter_tag_list: list[str] | None = None
) -> list[OCRResult]:
    """The raw reads of the predictor as the tag stream of surya.

    `task` is the task of the call that gave the reads; `filter_tag_list`
    names the tags to drop, as for the surya recognizer.
    """
    return [
        OCRResult(
            text_lines=[
                _tag_line(line, task, filter_tag_list) for line in result.text_lines
            ],
            image_bbox=result.image_bbox,
        )
        for result in results
    ]


def _tag_line(line: TextLine, task: str, filter_tag_list: list[str] | None) -> TextLine:
    chars = html_to_chars(vlm_to_html(line.text, task), line.polygon)
    chars = filter_blacklist_tags(chars, filter_tag_list)
    text = clean_math_tags(unwrap_math("".join(char.text for char in chars)))
    return TextLine(
        text=text,
        polygon=_copy(line.polygon),
        chars=chars,
        confidence=1,
        cut=line.cut,
    )


def crop(
    image: Image.Image, polygon: list[list[float]]
) -> tuple[Image.Image, list[list[float]]]:
    """The crop of the box around `polygon`, and that box in image pixels."""
    xs = [point[0] for point in polygon]
    ys = [point[1] for point in polygon]
    x0 = min(max(0, int(min(xs))), image.width - 1)
    y0 = min(max(0, int(min(ys))), image.height - 1)
    x1 = min(image.width, max(int(max(xs)), x0 + 1))
    y1 = min(image.height, max(int(max(ys)), y0 + 1))
    piece = _white_outside(image.crop((x0, y0, x1, y1)), polygon, x0, y0)
    if piece.width < MIN_SIDE or piece.height < MIN_SIDE:
        padded = Image.new(
            "RGB", (max(piece.width, MIN_SIDE), max(piece.height, MIN_SIDE)), "white"
        )
        padded.paste(piece, (0, 0))
        piece = padded
    box = [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]
    return piece, box


def _white_outside(
    piece: Image.Image, polygon: list[list[float]], x0: int, y0: int
) -> Image.Image:
    """Whiten what lies outside a slanted polygon, so a neighbor line stays out."""
    if len({p[0] for p in polygon}) <= 2 and len({p[1] for p in polygon}) <= 2:
        return piece
    mask = Image.new("L", piece.size, 0)
    ImageDraw.Draw(mask).polygon([(p[0] - x0, p[1] - y0) for p in polygon], fill=255)
    out = Image.new("RGB", piece.size, "white")
    out.paste(piece, mask=mask)
    return out


@dataclass(frozen=True)
class Loop:
    """A loop of a read: the read before `start` is sound; `kept` holds one copy.

    `keep` lists the pieces of the read after the loop that a second read must
    hold again to replace the first.
    """

    start: int
    kept: str
    keep: tuple[str, ...] = ()


def find_loop(text: str, at_limit: bool) -> Loop | None:
    """The loop of a read, or None; `at_limit` tells a read cut at the token limit."""
    text = text.rstrip()
    return _loop_tail(text, at_limit) or _loop_line(text, at_limit) or _loop_run(text)


def _is_cut_of(stub: str, piece: str) -> bool:
    """Whether `stub` is `piece` cut short, a closing mark of the cut allowed."""
    letters = iter(piece)
    return all(char in letters for char in stub)


def _loop_tail(text: str, at_limit: bool) -> Loop | None:
    """A piece repeated to the end, the last copy maybe cut short.

    A read that the model ends itself may close a loop with a stub shorter
    than the piece, as `<l>` after a run of cell tags.
    """
    best: tuple[int, int] | None = None
    for unit in range(1, min(LOOP_MAX_UNIT, len(text) // 2) + 1):
        ends = [len(text)] if at_limit else range(len(text), len(text) - unit, -1)
        for end in ends:
            start = end
            while start > unit and text[start - 1] == text[start - 1 - unit]:
                start -= 1
            covered = end - start + unit
            if at_limit:
                loop = (
                    covered // unit >= LIMIT_LOOP_REPEATS
                    and covered >= LIMIT_LOOP_CHARS
                )
            else:
                loop = (
                    covered // unit >= LOOP_REPEATS
                    and covered >= LOOP_CHARS
                    and _WORD_CHAR.search(text[start - unit : start]) is not None
                )
            stub = text[end:]
            if stub and not _is_cut_of(stub, text[end - unit : end]):
                continue
            if loop and (best is None or covered > best[0]):
                best = (covered, start)
    return None if best is None else Loop(best[1], text[: best[1]])


def _loop_line(text: str, at_limit: bool) -> Loop | None:
    """One line that fills most of the read; its later copies go."""
    lines = [line.strip() for line in text.split("\n") if line.strip()]
    if len(lines) < LOOP_REPEATS:
        return None
    line, count = Counter(lines).most_common(1)[0]
    if (
        count < LOOP_REPEATS
        or count < LOOP_LINE_SHARE * len(lines)
        or _WORD_CHAR.search(line) is None
        or (not at_limit and count * len(line) < LOOP_CHARS)
    ):
        return None
    start = 0
    for raw in text.split("\n"):
        start += len(raw)
        if raw.strip() == line:
            break
        start += 1
    rest = [piece for piece in text[start:].split("\n") if piece.strip() != line]
    keep = tuple(piece.strip() for piece in rest if piece.strip())
    return Loop(start, text[:start] + "\n".join(rest), keep)


def _loop_run(text: str) -> Loop | None:
    """One letter or digit run on; the run shrinks to one sign."""
    run = _CHAR_RUN.search(text)
    if run is None:
        return None
    after = text[run.end() :]
    keep = (after.strip(),) if after.strip() else ()
    return Loop(run.start() + 1, text[: run.start() + 1] + after, keep)


def settle_loop(first: str, loop: Loop, second: str, second_at_limit: bool) -> str:
    """The read of a looped crop from its first and its second read.

    The second read replaces the loop only when it repeats the first up to the
    loop and after it, ends before the token limit, and holds no loop itself;
    otherwise the loop keeps one copy. A second read equal to the first is
    stable, so the first stands: its repeat is data.
    """
    if not second_at_limit and second.rstrip() == first.rstrip():
        return first
    if (
        not second_at_limit
        and second.startswith(first[: loop.start])
        and all(piece in second for piece in loop.keep)
        and find_loop(second, at_limit=False) is None
    ):
        return second
    return loop.kept


class XiaomiRecognitionPredictor:
    """Reads the crops of the engine with one vision-language model.

    The call returns the raw read of each crop as the text of its `TextLine`,
    with no characters; `to_tag_stream` gives the lines that the engine uses.
    Generation is greedy with the key-value cache on, which the configuration
    of the model turns off. A read caught in a loop is read again with a
    repetition penalty. On CUDA a CUDA graph decodes a greedy read of one
    crop; `graph=False` leaves every read to `generate`.
    """

    def __init__(self, model: Any, processor: Any, device: str, graph: bool = True):
        self.model = model
        self.processor = processor
        self.device = device
        self.disable_tqdm = True
        tokenizer = processor.tokenizer
        self.stop_ids = {tokenizer.pad_token_id, tokenizer.eos_token_id}
        self.decoder = (
            GraphDecoder(model) if graph and str(device).startswith("cuda") else None
        )

    @classmethod
    def load(
        cls, device: str | None = None, dtype: Any = None, graph: bool = True
    ) -> XiaomiRecognitionPredictor:
        import torch
        from transformers import AutoModelForImageTextToText, AutoProcessor

        from raw2md_engine.surya.settings import settings

        if settings.MODEL_DIR is None:
            raise RuntimeError("the folder of the engine weights is not set")
        path = Path(settings.MODEL_DIR) / CHECKPOINT
        device = device or settings.TORCH_DEVICE_MODEL
        if dtype is None:
            capability = (
                torch.cuda.get_device_capability(device)
                if device.startswith("cuda")
                else None
            )
            dtype = getattr(torch, dtype_name(device, capability))
        processor = AutoProcessor.from_pretrained(path)
        processor.tokenizer.padding_side = "left"
        model = AutoModelForImageTextToText.from_pretrained(
            path, dtype=dtype, use_kernels=False
        )
        return cls(model.to(device).eval(), processor, device, graph)

    def __call__(
        self,
        images: list[Image.Image],
        bboxes: list[list[list[float]]] | None = None,
        polygons: list[list[list[list[float]]]] | None = None,
        recognition_batch_size: int | None = None,
        max_tokens: int | None = None,
    ) -> list[OCRResult]:
        """One `OCRResult` per image, one raw `TextLine` per box or polygon."""
        task = FORMULA_TASK if bboxes is not None else TEXT_TASK
        if bboxes is not None:
            polygons = [
                [[[b[0], b[1]], [b[2], b[1]], [b[2], b[3]], [b[0], b[3]]] for b in page]
                for page in bboxes
            ]
        if polygons is None:
            raise ValueError("the predictor reads given boxes or polygons")
        images = [
            image if image.mode == "RGB" else image.convert("RGB") for image in images
        ]
        limit = min(max_tokens or MAX_NEW_TOKENS, MAX_NEW_TOKENS)

        pieces: list[Image.Image] = []
        boxes: list[list[list[list[float]]]] = []
        for image, page_polygons in zip(images, polygons, strict=True):
            page_boxes = []
            for polygon in page_polygons:
                piece, box = crop(image, polygon)
                pieces.append(piece)
                page_boxes.append(box)
            boxes.append(page_boxes)

        reads = iter(
            self._read(
                pieces, task, limit, recognition_batch_size or DEFAULT_BATCH_SIZE
            )
        )
        return [
            OCRResult(
                text_lines=[
                    TextLine(text=text, polygon=box, chars=[], confidence=1, cut=cut)
                    for box, (text, cut) in zip(page_boxes, reads)
                ],
                image_bbox=[0, 0, image.size[0], image.size[1]],
            )
            for image, page_boxes in zip(images, boxes, strict=True)
        ]

    def _read(
        self, pieces: list[Image.Image], task: str, limit: int, batch_size: int
    ) -> list[tuple[str, bool]]:
        """The read of each piece, and whether the token limit cuts it."""
        order = sorted(
            range(len(pieces)), key=lambda i: pieces[i].width * pieces[i].height
        )
        texts = [""] * len(pieces)
        cuts = [False] * len(pieces)
        loops: dict[int, Loop] = {}
        for i, text, at_limit in self._generate(pieces, order, task, limit, batch_size):
            texts[i], cuts[i] = text, at_limit
            loop = find_loop(text, at_limit)
            if loop is not None:
                loops[i] = loop
        retries = self._generate(
            pieces,
            list(loops),
            task,
            limit,
            batch_size,
            repetition_penalty=RETRY_REPETITION_PENALTY,
        )
        for i, text, at_limit in retries:
            texts[i] = settle_loop(texts[i], loops[i], text, at_limit)
            if texts[i].rstrip() == text.rstrip():
                cuts[i] = at_limit
        return list(zip(texts, cuts, strict=True))

    def _generate(
        self,
        pieces: list[Image.Image],
        indices: list[int],
        task: str,
        limit: int,
        batch_size: int,
        **options: Any,
    ) -> Iterator[tuple[int, str, bool]]:
        """(index, read, whether the read ends at `limit`) for each piece read."""
        import torch

        for start in range(0, len(indices), batch_size):
            part = indices[start : start + batch_size]
            messages = [
                [
                    {
                        "role": "user",
                        "content": [
                            {"type": "image", "image": pieces[i]},
                            {"type": "text", "text": PROMPTS[task]},
                        ],
                    }
                ]
                for i in part
            ]
            inputs = self.processor.apply_chat_template(
                messages,
                add_generation_prompt=True,
                tokenize=True,
                return_dict=True,
                return_tensors="pt",
                processor_kwargs={"padding": True},
            ).to(self.device)
            with torch.inference_mode():
                out = self.generate(inputs, limit, **options)
            new = out[:, inputs["input_ids"].shape[-1] :]
            for i, row in zip(part, new, strict=True):
                written = sum(token not in self.stop_ids for token in row.tolist())
                text = self.processor.decode(row, skip_special_tokens=True)
                yield i, text, written >= limit

    def generate(self, inputs: Any, limit: int, **options: Any) -> Any:
        """The output ids of one batch of `inputs`, at most `limit` new tokens each.

        The graph decoder takes a greedy read with no other option; the rest,
        and each read that the decoder declines, go to `generate`.
        """
        if self.decoder is not None and not options:
            out = self.decoder.generate(inputs, limit)
            if out is not None:
                return out
        return self.model.generate(
            **inputs, max_new_tokens=limit, do_sample=False, use_cache=True, **options
        )
