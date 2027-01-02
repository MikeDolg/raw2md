"""Spreadsheet number formats, as far as the labels of a Word chart use them.

A chart part keeps each value as a plain number beside a format code such as
`0.0%`, `#,##0` or `d mmm yyyy`. A code outside the supported subset (a
fraction, an exponent, a condition, a scale by thousands) gives the plain
number, and an unsupported date code gives the ISO date: the value stays
right in both cases.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, localcontext
from itertools import groupby

GENERAL = "General"

_TOKEN_RE = re.compile(
    r"""
      "(?P<quoted>[^"]*)"
    | \\(?P<escaped>.)
    | (?P<space>_.)
    | (?P<fill>\*.)
    | \[\$(?P<symbol>[^\]-]*)(?:-(?P<locale>[0-9A-Fa-f]+))?\]
    | \[(?P<bracket>[^\]]*)\]
    | (?P<general>General)
    | (?P<code>.)
    """,
    re.VERBOSE | re.IGNORECASE | re.DOTALL,
)
_COLOR_RE = re.compile(
    r"black|blue|cyan|green|magenta|red|white|yellow|color\s?\d+", re.IGNORECASE
)
_DIGITS_RE = re.compile(r"(?P<whole>[#0?,]*)(?:\.(?P<fraction>[#0?]*))?")
_DATE_LETTERS = frozenset("ymdhs")
# The characters that a format shows as they are, without quotation marks.
_PLAIN = frozenset(" $-+()%:\u00a0\u202f\u20ac\u00a3\u00a5")
_GROUP_SPACES = frozenset(" \u00a0\u202f")

# The significant digits that the General format shows.
_GENERAL_DIGITS = 10
# The primary language of a Windows locale id sits in its low ten bits.
_LANGUAGE_BITS = 0x3FF
_ENGLISH = 0x09

_MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
_WEEKDAYS = (
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
)


@dataclass(frozen=True)
class _Token:
    text: str
    literal: bool


@dataclass(frozen=True)
class _Section:
    tokens: tuple[_Token, ...]
    # Month and weekday names follow the locale of the code.
    english: bool = True
    colored: bool = False


@dataclass(frozen=True)
class _NumberPattern:
    prefix: str = ""
    suffix: str = ""
    # None when the section shows its literals alone.
    digits: str | None = None
    percent: bool = False
    group: str = ","


def _sections(code: str) -> list[_Section] | None:
    """The `;` sections of a code; None when a bracket changes the value."""
    sections: list[_Section] = []
    tokens: list[_Token] = []
    english, colored = True, False
    for match in _TOKEN_RE.finditer(code):
        kind, text = match.lastgroup, match[0]
        if kind in {"quoted", "escaped"}:
            tokens.append(_Token(match[kind], literal=True))
        elif kind == "space":
            tokens.append(_Token(" ", literal=True))
        elif kind in {"symbol", "locale"}:
            tokens.append(_Token(match["symbol"], literal=True))
            locale = int(match["locale"] or "9", 16)
            english = english and locale & _LANGUAGE_BITS == _ENGLISH
        elif kind == "bracket":
            if not _COLOR_RE.fullmatch(match["bracket"]):
                return None
            colored = True
        elif text == ";":
            sections.append(_Section(tuple(tokens), english, colored))
            tokens, english, colored = [], True, False
        elif kind != "fill":
            tokens.append(_Token(text, literal=False))
    sections.append(_Section(tuple(tokens), english, colored))
    return sections


def _holds_date(section: _Section) -> bool:
    return any(
        not token.literal and token.text.lower() in _DATE_LETTERS
        for token in section.tokens
    )


def is_date(code: str) -> bool:
    """True when the code shows a number as a date or a time of day."""
    sections = _sections(code)
    return sections is not None and _holds_date(sections[0])


def _number_pattern(section: _Section) -> _NumberPattern | None:
    """The pattern of a section; None when it is outside the subset."""
    prefix, digits, gap = "", "", ""
    percent = False
    group = ","
    for token in section.tokens:
        text = token.text
        if not token.literal and (text in "#0?.," or text.lower() == "general"):
            if gap:
                # `# ##0` groups the thousands by the space in the middle.
                if not set(gap) <= _GROUP_SPACES or "." in digits:
                    return None
                digits += ","
                group, gap = gap[0], ""
            digits += text
            continue
        if not token.literal and text not in _PLAIN:
            return None
        percent = percent or (text == "%" and not token.literal)
        if digits:
            gap += text
        else:
            prefix += text
    return _NumberPattern(prefix, gap, digits or None, percent, group)


def _general(value: float) -> str:
    number = Decimal(repr(value))
    if number == number.to_integral_value():
        return f"{number:.0f}" if number else "0"
    with localcontext() as context:
        context.prec = _GENERAL_DIGITS
        number = (+number).normalize()
    return f"{number:f}"


def _digits_text(value: Decimal, digits: str, group: str) -> str | None:
    """A non-negative number in `digits`; None when `digits` is unsupported."""
    match = _DIGITS_RE.fullmatch(digits)
    # A comma at the end of the whole part divides the number by a thousand.
    if match is None or match["whole"].endswith(","):
        return None
    fraction_code = match["fraction"] or ""
    with localcontext() as context:
        # Room for every digit of the largest float.
        context.prec = 400
        rounded = value.quantize(Decimal(1).scaleb(-len(fraction_code)), ROUND_HALF_UP)
    whole, _, fraction = f"{rounded:f}".partition(".")
    optional = len(fraction_code) - (fraction_code.rfind("0") + 1)
    while optional and fraction.endswith("0"):
        fraction = fraction[:-1]
        optional -= 1
    least = match["whole"].count("0")
    whole = "" if whole == "0" and not least else whole.zfill(least)
    if "," in match["whole"] and whole:
        whole = f"{int(whole):,}".replace(",", group)
    return f"{whole}.{fraction}" if fraction else whole


def _number_text(value: float, sections: list[_Section]) -> str | None:
    index = 0
    if value < 0 and len(sections) > 1:
        index = 1
    elif value == 0 and len(sections) > 2:
        index = 2
    pattern = _number_pattern(sections[index])
    if pattern is None:
        return None
    if pattern.digits is None:
        return (pattern.prefix + pattern.suffix).strip()
    number = abs(Decimal(repr(value)))
    if pattern.percent:
        number *= 100
    if pattern.digits.lower() == "general":
        text: str | None = _general(float(number))
    else:
        text = _digits_text(number, pattern.digits, pattern.group)
    if text is None:
        return None
    # A section of its own shows the sign of a negative number itself, unless
    # it shows it by a color, which a label here does not have.
    own_sign = index == 1 and (
        not sections[1].colored or bool(set("-(") & set(pattern.prefix))
    )
    sign = "-" if value < 0 and not own_sign and text.strip("0.,") else ""
    return (sign + pattern.prefix + text + pattern.suffix).strip()


def _moment(serial: float, *, date1904: bool) -> datetime | None:
    if date1904:
        base = datetime(1904, 1, 1)  # noqa: DTZ001 -- a serial date has no zone
    else:
        # The 1900 calendar holds a 29 February that never was.
        base = datetime(1899, 12, 30 if serial >= 60 else 31)  # noqa: DTZ001 -- a serial date has no zone
    if serial < 0:
        return None
    try:
        return (base + timedelta(days=serial, seconds=0.5)).replace(microsecond=0)
    except OverflowError:
        return None


def _iso(moment: datetime, serial: float) -> str:
    if serial < 1:
        return moment.time().isoformat()
    if moment.time().isoformat() == "00:00:00":
        return moment.date().isoformat()
    return moment.isoformat(sep=" ")


def _date_field(letter: str, size: int, moment: datetime, *, minutes: bool) -> str:
    if letter == "y":
        return f"{moment.year:04d}" if size > 2 else f"{moment.year % 100:02d}"
    if letter in "md" and size > 2 and not minutes:
        name = (
            _MONTHS[moment.month - 1] if letter == "m" else _WEEKDAYS[moment.weekday()]
        )
        return name if size > 3 else name[:3]
    number = {
        "m": moment.minute if minutes else moment.month,
        "d": moment.day,
        "h": moment.hour,
        "s": moment.second,
    }[letter]
    return f"{number:0{min(size, 2)}d}"


def _date_text(moment: datetime, section: _Section) -> str | None:
    """The date in the code of a section; None when it is outside the subset."""
    runs = [
        (key, len(list(run)))
        for key, run in groupby(
            (token.text, True) if token.literal else (token.text.lower(), False)
            for token in section.tokens
        )
    ]
    fields = [
        (place, text)
        for place, ((text, literal), _) in enumerate(runs)
        if not literal and text in _DATE_LETTERS
    ]
    minutes = {
        place
        for number, (place, text) in enumerate(fields)
        if text == "m"
        and (
            (number and fields[number - 1][1] == "h")
            or (number + 1 < len(fields) and fields[number + 1][1] == "s")
        )
    }
    parts: list[str] = []
    for place, ((text, literal), size) in enumerate(runs):
        if literal or text in "/-.,: ":
            parts.append(text * size)
        elif text in _DATE_LETTERS:
            named = text in "md" and size > 2 and place not in minutes
            # Five letters and more give an initial, which names no month.
            if named and (size > 4 or not section.english):
                return None
            parts.append(_date_field(text, size, moment, minutes=place in minutes))
        else:
            return None
    return "".join(parts).strip()


def format_value(value: float, code: str, *, date1904: bool = False) -> str:
    """The text that a format code gives a value."""
    sections = _sections(code)
    if sections is None:
        return _general(value)
    if _holds_date(sections[0]):
        moment = _moment(value, date1904=date1904)
        if moment is None:
            return _general(value)
        return _date_text(moment, sections[0]) or _iso(moment, value)
    text = _number_text(value, sections)
    return _general(value) if text is None else text


def is_percent(code: str) -> bool:
    """True when the code shows a share of one as a percentage."""
    sections = _sections(code)
    pattern = _number_pattern(sections[0]) if sections else None
    return pattern is not None and pattern.percent


def axis_format(code: str) -> dict[str, object]:
    """The code as the `axisLabel.formatter` object of `raw2md.echarts.draw`."""
    sections = _sections(code)
    pattern = _number_pattern(sections[0]) if sections else None
    if pattern is None or pattern.digits is None:
        pattern = _NumberPattern()
    return {
        "prefix": pattern.prefix.lstrip(),
        "suffix": pattern.suffix.rstrip(),
        "group": pattern.group if "," in (pattern.digits or "") else "",
        "scale": 100 if pattern.percent else 1,
    }
