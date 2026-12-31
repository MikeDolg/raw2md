# Modified by the raw2md authors. See NOTICE.
import ctypes
import math

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

from raw2md_engine.pdftext.pdf.utils import LINE_BREAKS, get_fontname
from raw2md_engine.pdftext.schema import Bbox, Char, Chars, Span, Spans

SOFT_HYPHEN = "\u00ad"


def _is_pair(high: str, low: str) -> bool:
    return "\ud800" <= high <= "\udbff" and "\udc00" <= low <= "\udfff"


def _font_extent(textpage: pdfium.PdfTextPage, i: int, cache: dict) -> tuple | None:
    """The ascent and the descent of the font of a character, for the size 1."""
    text_object = pdfium_c.FPDFText_GetTextObject(textpage, i)
    if not text_object:
        return None
    font = pdfium_c.FPDFTextObj_GetFont(text_object)
    if not font:
        return None
    key = ctypes.addressof(font.contents)
    if key not in cache:
        ascent, descent = ctypes.c_float(), ctypes.c_float()
        known = pdfium_c.FPDFFont_GetAscent(
            font, 1.0, ascent
        ) and pdfium_c.FPDFFont_GetDescent(font, 1.0, descent)
        cache[key] = (ascent.value, descent.value) if known else None
    return cache[key]


def _em_edges(
    textpage: pdfium.PdfTextPage, i: int, frame: tuple, cache: dict
) -> tuple[float, float]:
    """The bottom and the top of a character frame that is one font size tall.

    PDFium draws the loose frame from the ascent and the descent of the font, so
    two fonts of one size on one baseline get different frames. Here the two
    values only place the baseline, and the frames of the fonts agree.
    """
    bottom, top = frame[1], frame[3]
    extent = _font_extent(textpage, i, cache)
    if extent is None or extent[0] <= extent[1]:
        return bottom, top
    matrix = pdfium_c.FS_MATRIX()
    x, y = ctypes.c_double(), ctypes.c_double()
    if not (
        pdfium_c.FPDFText_GetMatrix(textpage, i, matrix)
        and pdfium_c.FPDFText_GetCharOrigin(textpage, i, x, y)
    ):
        return bottom, top
    ascent, descent = extent
    size = matrix.a * pdfium_c.FPDFText_GetFontSize(textpage, i)
    # The frame of vertical writing does not stand on the baseline.
    if size <= 0 or not bottom - 0.1 <= y.value <= top + 0.1:
        return bottom, top
    em_bottom = y.value + size * descent / (ascent - descent)
    return em_bottom, em_bottom + size


def get_chars(
    textpage: pdfium.PdfTextPage,
    page_bbox: list[float],
    page_rotation: int,
    quote_loosebox=True,
) -> Chars:
    chars: Chars = []
    fonts: dict = {}

    x_start, y_start, x_end, y_end = page_bbox
    page_width = math.ceil(abs(x_end - x_start))
    page_height = math.ceil(abs(y_end - y_start))

    def to_page(box: tuple) -> Bbox:
        cx_start, cy_start, cx_end, cy_end = box

        cx_start -= x_start
        cx_end -= x_start
        cy_start -= y_start
        cy_end -= y_start

        ty_start = page_height - cy_start
        ty_end = page_height - cy_end

        bbox_coords = [
            min(cx_start, cx_end),
            min(ty_start, ty_end),
            max(cx_start, cx_end),
            max(ty_start, ty_end),
        ]
        return Bbox(bbox_coords).rotate(page_width, page_height, page_rotation)

    for i in range(textpage.count_chars()):
        text = chr(pdfium_c.FPDFText_GetUnicode(textpage, i))

        rotation = pdfium_c.FPDFText_GetCharAngle(textpage, i)
        loosebox = (rotation == 0) and (text != "'" or quote_loosebox)

        char_box = textpage.get_charbox(i, loose=loosebox)
        frame = bbox = to_page(char_box)
        if loosebox:
            bottom, top = _em_edges(textpage, i, char_box, fonts)
            bbox = to_page((char_box[0], bottom, char_box[2], top))

        # PDFium reads a code point above U+FFFF as two UTF-16 halves, and the
        # text cleanup drops a half that stays alone
        if chars and _is_pair(chars[-1]["char"], text):
            pair = chars[-1]["char"] + text
            chars[-1]["char"] = pair.encode("utf-16-le", "surrogatepass").decode(
                "utf-16-le"
            )
            chars[-1]["bbox"] = chars[-1]["bbox"].merge(bbox)
            chars[-1]["frame"] = chars[-1]["frame"].merge(frame)
            continue

        fontname, fontflag = get_fontname(textpage, i)
        fontsize = pdfium_c.FPDFText_GetFontSize(textpage, i)
        fontweight = pdfium_c.FPDFText_GetFontWeight(textpage, i)

        char_dict: Char = {
            "bbox": bbox,
            "frame": frame,
            "char": text,
            "rotation": rotation,
            "font": {
                "name": fontname,
                "flags": fontflag,
                "size": fontsize,
                "weight": fontweight,
            },
            "char_idx": i,
        }
        chars.append(char_dict)

    # A page prints the soft hyphen at the end of a row and nowhere else, and
    # the text cleanup drops it.
    for i, char in enumerate(chars):
        if char["char"] == SOFT_HYPHEN and (
            i + 1 == len(chars) or chars[i + 1]["char"] in LINE_BREAKS
        ):
            char["char"] = "-"

    return chars


def deduplicate_chars(chars: Chars) -> Chars:
    # we first construct words from the chars and then deduplicate them
    words: Spans = []
    word: Span = None

    def word_break():
        words.append(
            {
                "bbox": char["bbox"],
                "text": char["char"],
                "rotation": char["rotation"],
                "font": char["font"],
                "char_start_idx": char["char_idx"],
                "char_end_idx": char["char_idx"],
                "chars": [char],
                "url": "",
            }
        )

    for char in chars:
        if words:
            word = words[-1]

        if not word:
            word_break()
            continue

        # we also break on hyphenation
        if any(word["text"].endswith(x) for x in ["\n", " ", "\x02"]):
            word_break()
            continue

        # we break on any change in font info - optimized comparison
        char_font = char["font"]
        word_font = word["font"]
        if any(
            char_font[k] != word_font[k] for k in ["name", "flags", "size", "weight"]
        ):
            word_break()
            continue

        if char["rotation"] != word["rotation"]:
            word_break()
            continue

        word["text"] += char["char"]
        word["char_end_idx"] = char["char_idx"]
        word["bbox"] = word["bbox"].merge(char["bbox"])
        word["chars"].append(char)

    # deduplicate words - use tuple keys instead of strings
    seen = set()
    deduped = []
    for word in words:
        # Round the bbox coordinates
        bbox = word["bbox"].bbox
        bbox_rounded = tuple(round(x, 0) for x in bbox)

        key = (
            bbox_rounded,
            word["text"],
            word["rotation"],
            word["font"]["name"],
            word["font"]["flags"],
            word["font"]["size"],
            word["font"]["weight"],
        )
        if key not in seen:
            seen.add(key)
            deduped.append(word)

    return [char for word in deduped for char in word["chars"]]
