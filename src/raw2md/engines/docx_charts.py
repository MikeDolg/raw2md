"""The native charts of a Word file, as options for `raw2md.echarts.draw`.

A chart part (`word/charts/chartN.xml`) holds the cached values of the chart
beside its type, axes, labels, and colors. The reader turns the part into an
ECharts option, and it refuses the whole chart when a part of it has no
counterpart: an incomplete chart misleads the reader more than a missing one.

The text of every value label is formatted here, so a label shows the source
value even where the geometry holds a share of it.
"""

from __future__ import annotations

import colorsys
import math
import posixpath
import re
import zlib
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from raw2md.echarts import text_width
from raw2md.engines.docx_formats import (
    GENERAL,
    axis_format,
    format_value,
    is_date,
    is_percent,
)

Json = dict[str, object]

# A part past this size holds more points than the drawing sandbox can take.
_MAX_PART_BYTES = 8 * 1024 * 1024
# The points are allocated by a count that the part states, not by its size.
_MAX_POINTS = 200_000
# Excel takes 255 series in a chart; past that a legend tells nothing apart.
_MAX_NAMES = 255

_DOCUMENT = "word/document.xml"

_CARTESIAN = {
    "barChart": "bar",
    "bar3DChart": "bar",
    "lineChart": "line",
    "line3DChart": "line",
    "areaChart": "area",
    "area3DChart": "area",
    "scatterChart": "scatter",
}
_ROUND = {"pieChart": "pie", "pie3DChart": "pie", "doughnutChart": "doughnut"}

_NUMBER_RE = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")

# The Office theme, for a file without a theme of its own.
_OFFICE_THEME = {
    "dk1": "000000",
    "lt1": "FFFFFF",
    "dk2": "44546A",
    "lt2": "E7E6E6",
    "accent1": "4472C4",
    "accent2": "ED7D31",
    "accent3": "A5A5A5",
    "accent4": "FFC000",
    "accent5": "5B9BD5",
    "accent6": "70AD47",
    "hlink": "0563C1",
    "folHlink": "954F72",
}
_COLOR_MAP = {"bg1": "lt1", "tx1": "dk1", "bg2": "lt2", "tx2": "dk2"}
# The brightness of each further round of the six accents: `lumMod`, `lumOff`.
_ACCENT_ROUNDS = (
    (1.0, 0.0),
    (0.6, 0.0),
    (0.8, 0.2),
    (0.8, 0.0),
    (0.6, 0.4),
    (0.5, 0.0),
    (0.7, 0.3),
    (0.7, 0.0),
    (0.5, 0.5),
)
_NO_COLOR = "transparent"

_FONT_PX = 12
_LINE_PX = 14
_TITLE_FONT_PX = 16
_MARGIN_PX = 12
_LEGEND_ICON_PX = 38
_LEGEND_ROW_PX = 22
_SYMBOL_PX = 6
# The line from a slice to its label, with the gaps at both ends.
_PIE_LINE_PX = 45
# ECharts breaks the legend line at an empty name, so a blank name is one
# zero-width space.
_BLANK = "\u200b"


class _RefusalError(Exception):
    """The chart holds something that the option cannot carry."""


@dataclass(frozen=True)
class WordChart:
    """A chart of a Word file; `option` is None when it cannot be drawn."""

    title: str | None
    option: Json | None


# --- XML -------------------------------------------------------------------


def _name(node: ET.Element) -> str:
    return node.tag.rpartition("}")[2]


def _find(node: ET.Element | None, path: str) -> ET.Element | None:
    """The descendant at `a/b/c`, in any namespace: a strict file has its own."""
    if node is None:
        return None
    return node.find("/".join(f"{{*}}{step}" for step in path.split("/")))


def _all(node: ET.Element | None, path: str) -> list[ET.Element]:
    if node is None:
        return []
    return node.findall("/".join(f"{{*}}{step}" for step in path.split("/")))


def _children(node: ET.Element | None) -> list[ET.Element]:
    return [] if node is None else list(node)


def _value(node: ET.Element | None, path: str) -> str | None:
    found = _find(node, path)
    return None if found is None else found.get("val")


def _flag(node: ET.Element | None, path: str) -> bool:
    """A boolean element: absent is False, and one without `val` is True."""
    found = _find(node, path)
    return found is not None and found.get("val", "1") not in {"0", "false", "off"}


def _number(text: str) -> float:
    text = text.strip()
    number = float(text) if _NUMBER_RE.fullmatch(text) else math.inf
    if not math.isfinite(number):
        raise _RefusalError(f"not a number: {text[:40]}")
    return number


def _optional_number(node: ET.Element | None, path: str) -> float | None:
    text = _value(node, path)
    return None if text is None else _number(text)


def _count(text: str | None, default: int = 0) -> int:
    """An index or a count of the schema, which is never negative."""
    if text is None:
        return default
    if not re.fullmatch(r"[0-9]{1,10}", text):
        raise _RefusalError(f"not a count: {text[:40]}")
    return int(text)


def _rich_text(node: ET.Element | None, fields: Mapping[str, str] | None = None) -> str:
    """The text of a rich body, with its fields replaced by their values."""
    lines: list[str] = []
    for paragraph in _all(node, "p"):
        parts: list[str] = []
        for run in paragraph:
            text = _find(run, "t")
            shown = "" if text is None else text.text or ""
            if _name(run) == "fld":
                shown = (fields or {}).get(run.get("type", ""), shown)
            parts.append("\n" if _name(run) == "br" else shown)
        lines.append("".join(parts))
    return "\n".join(lines).strip()


def _one_line(text: str) -> str:
    return " ".join(text.split())


# --- Archive ---------------------------------------------------------------


def _read_xml(archive: ZipFile, part: str) -> ET.Element | None:
    """The root of a part; None when it is absent, too large, or broken."""
    try:
        if archive.getinfo(part).file_size > _MAX_PART_BYTES:
            return None
        return ET.fromstring(archive.read(part))  # noqa: S314 -- size-limited above; expat stops an entity bomb
    # RuntimeError covers an encrypted entry and an unknown compression.
    except (KeyError, BadZipFile, zlib.error, EOFError, RuntimeError, ET.ParseError):
        return None


def relations(archive: ZipFile, part: str) -> Iterator[tuple[str, str, str]]:
    """The id, the kind, and the target part of each relationship of a part.

    The empty part stands for the package itself.
    """
    folder, name = posixpath.split(part)
    links = _read_xml(archive, posixpath.join(folder, "_rels", f"{name}.rels"))
    for link in _all(links, "Relationship"):
        target = posixpath.join("/", folder, link.get("Target", ""))
        yield (
            link.get("Id", ""),
            link.get("Type", "").rpartition("/")[2],
            posixpath.normpath(target).lstrip("/"),
        )


def _related(archive: ZipFile, part: str, kind: str) -> ET.Element | None:
    """The part that `part` points to by a relationship of this kind."""
    for _, found, target in relations(archive, part):
        if found == kind:
            return _read_xml(archive, target)
    return None


# --- Colors ----------------------------------------------------------------


def _share(text: str) -> float:
    """A share of one: `75000` in a transitional file, `75%` in a strict one."""
    if text.endswith("%"):
        return _number(text[:-1]) / 100
    return _number(text) / 100_000


def _linear(channel: float) -> float:
    return channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4


def _gamma(channel: float) -> float:
    return (
        channel * 12.92
        if channel <= 0.0031308
        else 1.055 * channel ** (1 / 2.4) - 0.055
    )


def _brighten(
    rgb: tuple[float, float, float], factor: float, offset: float
) -> tuple[float, float, float]:
    hue, light, saturation = colorsys.rgb_to_hls(*rgb)
    light = min(1.0, max(0.0, light * factor + offset))
    return colorsys.hls_to_rgb(hue, light, saturation)


def _modified(rgb: tuple[float, float, float], color: ET.Element) -> str:
    alpha = 1.0
    for change in color:
        kind = _name(change)
        if kind not in {"lumMod", "lumOff", "shade", "tint", "alpha"}:
            continue
        share = _share(change.get("val", "100000"))
        if kind == "lumMod":
            rgb = _brighten(rgb, share, 0)
        elif kind == "lumOff":
            rgb = _brighten(rgb, 1, share)
        elif kind == "alpha":
            alpha = share
        else:
            # `shade` mixes with black and `tint` with white, in linear light.
            white = 1 - share if kind == "tint" else 0
            red, green, blue = (
                _gamma(min(1.0, _linear(channel) * share + white)) for channel in rgb
            )
            rgb = (red, green, blue)
    return _css(rgb, alpha)


def _css(rgb: Iterable[float], alpha: float = 1.0) -> str:
    red, green, blue = (round(channel * 255) for channel in rgb)
    if alpha < 1:
        return f"rgba({red},{green},{blue},{alpha:.3g})"
    return f"#{red:02x}{green:02x}{blue:02x}"


def _rgb(text: str) -> tuple[float, float, float] | None:
    if not re.fullmatch(r"[0-9A-Fa-f]{6}", text):
        return None
    red, green, blue = bytes.fromhex(text)
    return red / 255, green / 255, blue / 255


class _Palette:
    """The colors of the theme, and the automatic colors of the series."""

    def __init__(
        self,
        theme: ET.Element | None,
        override: ET.Element | None,
        color_map: ET.Element | None,
    ) -> None:
        self._colors = dict(_OFFICE_THEME)
        schemes = (
            _find(theme, "themeElements/clrScheme"),
            _find(override, "clrScheme"),
        )
        for entry in (entry for scheme in schemes for entry in _children(scheme)):
            for color in entry:
                text = color.get("lastClr") or color.get("val", "")
                if _rgb(text):
                    self._colors[_name(entry)] = text
        self._map = {
            **_COLOR_MAP,
            **(color_map.attrib if color_map is not None else {}),
        }

    def fill(self, shape: ET.Element | None) -> str | None:
        """The flat fill of a shape or a line; None when it is automatic."""
        if _find(shape, "noFill") is not None:
            return _NO_COLOR
        solid = _find(shape, "solidFill")
        color = next(iter(_children(solid)), None)
        if color is None:
            return None
        text = color.get("lastClr") or color.get("val", "")
        if _name(color) == "schemeClr":
            text = self._colors.get(self._map.get(text, text), "")
        rgb = _rgb(text)
        return None if rgb is None else _modified(rgb, color)

    def automatic(self, index: int) -> str:
        rgb = _rgb(self._colors[f"accent{index % 6 + 1}"])
        assert rgb is not None
        factor, offset = _ACCENT_ROUNDS[index // 6 % len(_ACCENT_ROUNDS)]
        return _css(_brighten(rgb, factor, offset))


# --- Cached data -----------------------------------------------------------


@dataclass(frozen=True)
class _Cell:
    text: str
    code: str


@dataclass(frozen=True)
class _Cache:
    cells: list[_Cell | None]
    numeric: bool


def _cells(cache: ET.Element) -> list[_Cell | None]:
    """The points of a cache by their `idx`; an absent point is None."""
    code_node = _find(cache, "formatCode")
    code = (None if code_node is None else code_node.text) or GENERAL
    points: dict[int, _Cell] = {}
    for point in _all(cache, "pt"):
        text = _find(point, "v")
        if text is not None and text.text is not None:
            points[_count(point.get("idx"))] = _Cell(
                text.text, point.get("formatCode") or code
            )
    filled = max(points, default=-1) + 1
    count = _count(_value(cache, "ptCount"), filled)
    if filled > count:
        raise _RefusalError("a point outside the point count")
    return [points.get(index) for index in range(count)]


def _levels(cache: ET.Element) -> list[_Cell | None]:
    """The categories of several levels, each joined from the outer level in."""
    count = _count(_value(cache, "ptCount"))
    names = [""] * count
    for number, level in enumerate(_all(cache, "lvl")):
        held = ""
        cells = _cells(level)
        for index in range(count):
            cell = cells[index] if index < len(cells) else None
            # An outer name stands once, at the first category of its group.
            held = cell.text if cell else held if number else ""
            names[index] = ", ".join(filter(None, (held, names[index])))
    return [_Cell(name, GENERAL) if name else None for name in names]


def _cache(node: ET.Element | None) -> _Cache | None:
    """The data of a series element; a reference without a copy is a refusal."""
    if node is None:
        return None
    for source in node:
        kind = _name(source)
        if kind.endswith("Lit"):
            return _Cache(_cells(source), kind == "numLit")
        if kind == "multiLvlStrRef":
            cache = _find(source, "multiLvlStrCache")
            if cache is not None:
                return _Cache(_levels(cache), numeric=False)
        elif kind.endswith("Ref"):
            cache = _find(source, "numCache" if kind == "numRef" else "strCache")
            if cache is not None:
                return _Cache(_cells(cache), kind == "numRef")
    raise _RefusalError(f"no cached values in {_name(node)}")


def _numbers(cells: Iterable[_Cell | None]) -> list[float | None]:
    # A cell with an error, such as `#N/A`, is a blank point.
    return [
        None if cell is None or cell.text.startswith("#") else _number(cell.text)
        for cell in cells
    ]


# --- Series ----------------------------------------------------------------


@dataclass(frozen=True)
class _Labels:
    """The data labels of a series: its own settings and those of a point."""

    common: ET.Element | None
    points: Mapping[int, ET.Element]
    ranges: list[_Cell | None]
    default_value: bool

    def of(self, index: int) -> ET.Element | None:
        node = self.points.get(index, self.common)
        return None if _flag(node, "delete") else node


@dataclass
class _Series:
    node: ET.Element
    index: int
    name: str
    values: list[float | None]
    codes: list[str]
    labels: _Labels
    categories: _Cache | None = None
    x_values: list[float] = field(default_factory=list)


@dataclass
class _Group:
    """One chart type of the plot area with its series."""

    node: ET.Element
    kind: str
    series: list[_Series]

    @property
    def grouping(self) -> str:
        return _value(self.node, "grouping") or ""

    @property
    def stacked(self) -> bool:
        return self.grouping in {"stacked", "percentStacked"}

    @property
    def percent(self) -> bool:
        return self.grouping == "percentStacked"


def _series_name(node: ET.Element, index: int) -> str:
    source = _find(node, "tx")
    direct = _find(source, "v")
    if direct is not None:
        name = direct.text or ""
    else:
        cache = _cache(source)
        name = " ".join(cell.text for cell in cache.cells if cell) if cache else ""
    return _one_line(name) or f"Series{index + 1}"


def _read_labels(node: ET.Element, group: ET.Element, *, table: bool) -> _Labels:
    own = _find(node, "dLbls")
    ranges = node.find("./{*}extLst/{*}ext/{*}datalabelsRange/{*}dlblRangeCache")
    return _Labels(
        common=_find(group, "dLbls") if own is None else own,
        points={_count(_value(point, "idx")): point for point in _all(own, "dLbl")},
        ranges=[] if ranges is None else _cells(ranges),
        default_value=table,
    )


def _read_series(
    node: ET.Element, group: ET.Element, kind: str, *, table: bool
) -> _Series:
    index = _count(_value(node, "idx"))
    values = _cache(_find(node, "yVal" if kind == "scatter" else "val"))
    if values is None:
        raise _RefusalError("a series without values")
    series = _Series(
        node=node,
        index=index,
        name=_series_name(node, index),
        values=_numbers(values.cells),
        codes=[cell.code if cell else GENERAL for cell in values.cells],
        labels=_read_labels(node, group, table=table),
    )
    if kind == "scatter":
        series.x_values = _x_values(_cache(_find(node, "xVal")), series.values)
    else:
        series.categories = _cache(_find(node, "cat"))
    return series


def _x_values(cache: _Cache | None, values: Sequence[float | None]) -> list[float]:
    # Word numbers the points of a scatter chart when X holds no numbers.
    if cache is None or not cache.numeric:
        return [float(index + 1) for index in range(len(values))]
    numbers = _numbers(cache.cells)
    result: list[float] = []
    for index, value in enumerate(values):
        number = numbers[index] if index < len(numbers) else None
        if number is None and value is not None:
            raise _RefusalError("a point without X")
        result.append(0.0 if number is None else number)
    return result


def _read_groups(plot: ET.Element) -> list[_Group]:
    table = _find(plot, "dTable") is not None
    groups: list[_Group] = []
    for node in plot:
        name = _name(node)
        if not name.endswith("Chart") and name != "AlternateContent":
            continue
        kind = _CARTESIAN.get(name) or _ROUND.get(name)
        if kind is None:
            raise _RefusalError(f"an unsupported type: {name}")
        nodes = sorted(
            _all(node, "ser"), key=lambda item: _count(_value(item, "order"))
        )
        if nodes:
            series = [_read_series(item, node, kind, table=table) for item in nodes]
            groups.append(_Group(node, kind, series))
    if not groups:
        raise _RefusalError("no series")
    return groups


def _make_names_distinct(names: Sequence[str]) -> list[str]:
    """ECharts joins the series of one name, so a repeat gets a blank tail."""
    if len(names) > _MAX_NAMES:
        raise _RefusalError("too many series or slices")
    seen: set[str] = set()
    result: list[str] = []
    for name in names:
        distinct = name or _BLANK
        while distinct in seen:
            distinct += _BLANK
        seen.add(distinct)
        result.append(distinct)
    return result


# --- Data labels -----------------------------------------------------------


def _own_code(node: ET.Element | None) -> str | None:
    """The format code that labels or an axis set over that of the data."""
    form = _find(node, "numFmt")
    if form is None or form.get("sourceLinked", "0") not in {"0", "false"}:
        return None
    return form.get("formatCode")


def _label_text(
    series: _Series, index: int, category: str, share: float | None, *, date1904: bool
) -> str:
    """The text of the label of a point; empty when it has none."""
    value = series.values[index]
    node = series.labels.of(index)
    table = series.labels.default_value
    if value is None or (node is None and not table):
        return ""
    own = _own_code(node) or _own_code(series.labels.common)
    percent_code = own if own and is_percent(own) else "0%"
    percent = "" if share is None else format_value(share, percent_code)
    if share is not None and own == percent_code and _flag(node, "showPercent"):
        own = None
    cells = series.labels.ranges
    cell = cells[index] if index < len(cells) else None
    number = format_value(value, own or series.codes[index], date1904=date1904)
    fields = {
        "SERIESNAME": series.name,
        "CATEGORYNAME": category,
        "XVALUE": category,
        "VALUE": number,
        "YVALUE": number,
        "PERCENTAGE": percent,
        "CELLRANGE": cell.text if cell else "",
    }
    custom = _find(node, "tx/rich")
    if custom is not None:
        return _rich_text(custom, fields)
    shown = {
        "CELLRANGE": _flag(node, "extLst/ext/showDataLabelsRange"),
        "SERIESNAME": _flag(node, "showSerName"),
        "CATEGORYNAME": _flag(node, "showCatName"),
        "VALUE": _flag(node, "showVal") or table,
        "PERCENTAGE": _flag(node, "showPercent"),
    }
    separator = _find(node, "separator")
    mark = ", " if separator is None else separator.text or " "
    return mark.join(fields[name] for name in shown if shown[name] and fields[name])


def _bar_position(place: str | None, value: float, *, flat: bool, stacked: bool) -> str:
    place = place or ("ctr" if stacked else "outEnd")
    if place == "ctr":
        return "inside"
    if place == "outEnd":
        return "outside"
    far = (place == "inEnd") == (value >= 0)
    if flat:
        return "insideRight" if far else "insideLeft"
    return "insideTop" if far else "insideBottom"


_POINT_POSITIONS = {"t": "top", "b": "bottom", "l": "left", "ctr": "inside"}


def _label(text: str, position: str) -> Json:
    """A visible label; `overflow` keeps ECharts from cutting a long one."""
    # ECharts reads `{b}` in a label as the name of the point.
    return {
        "show": True,
        "position": position,
        "overflow": "break",
        "lineHeight": _LINE_PX,
        "formatter": text.replace("{", "{" + _BLANK),
    }


def _label_place(series: _Series, index: int) -> str | None:
    node = series.labels.of(index)
    return _value(node, "dLblPos") or _value(series.labels.common, "dLblPos")


# --- Axes ------------------------------------------------------------------


@dataclass
class _Axis:
    """An axis of the option with the series that are measured on it."""

    node: ET.Element
    side: str
    category: bool
    groups: list[_Group] = field(default_factory=list)
    names: list[str] = field(default_factory=list)
    # The places of `names` along the axis: a date axis sorts them.
    order: list[int] = field(default_factory=list)

    @property
    def deleted(self) -> bool:
        return _flag(self.node, "delete")

    @property
    def labelled(self) -> bool:
        return not self.deleted and _value(self.node, "tickLblPos") != "none"

    @property
    def series(self) -> Iterator[_Series]:
        return (series for group in self.groups for series in group.series)

    @property
    def code(self) -> str:
        """The format code of the numbers that the axis shows."""
        if any(group.percent for group in self.groups):
            return "0%"
        own = _own_code(self.node)
        if own is not None:
            return own
        if self.side == "x" and self.groups[0].kind == "scatter":
            source = _cache(_find(self.groups[0].series[0].node, "xVal"))
            cells = source.cells if source and source.numeric else []
            return next((cell.code for cell in cells if cell), GENERAL)
        return next(
            (series.codes[0] for series in self.series if series.codes), GENERAL
        )


class _Axes:
    """The axes of the plot area, each with a place in `xAxis` or `yAxis`."""

    def __init__(self, plot: ET.Element) -> None:
        self._nodes = {
            _value(node, "axId"): node
            for node in plot
            if _name(node) in {"catAx", "dateAx", "valAx"}
        }
        self.sides: dict[str, list[_Axis]] = {"x": [], "y": []}

    def join(self, group: _Group) -> tuple[_Axis, _Axis]:
        """The category or X axis of a group, and its value axis."""
        nodes = [
            self._nodes[node.get("val")]
            for node in _all(group.node, "axId")
            if node.get("val") in self._nodes
        ]
        if len(nodes) != 2:
            raise _RefusalError("a chart type without its two axes")
        across = [_value(node, "axPos") in {"l", "r"} for node in nodes]
        if group.kind == "scatter":
            swap = across == [True, False]
        else:
            swap = _name(nodes[0]) == "valAx"
        base, measure = reversed(nodes) if swap else nodes
        category = group.kind != "scatter"
        if (_name(base) != "valAx") != category or _name(measure) != "valAx":
            raise _RefusalError("the axes do not fit the chart type")
        flat = group.kind == "bar" and _value(group.node, "barDir") == "bar"
        return (
            self._place(base, "y" if flat else "x", group, category=category),
            self._place(measure, "x" if flat else "y", group, category=False),
        )

    def _place(
        self, node: ET.Element, side: str, group: _Group, *, category: bool
    ) -> _Axis:
        axes = self.sides[side]
        axis = next((axis for axis in axes if axis.node is node), None)
        if axis is None:
            axis = _Axis(node, side, category)
            # Word measures the series of a deleted second axis on the first.
            if axis.deleted and axes and axes[0].category == category:
                axis = axes[0]
            else:
                axes.append(axis)
        axis.groups.append(group)
        return axis


def _name_categories(axis: _Axis, *, date1904: bool) -> None:
    source = next((item.categories for item in axis.series if item.categories), None)
    cells = source.cells if source else []
    count = max([len(cells), *(len(series.values) for series in axis.series)])
    numeric = source is not None and source.numeric
    names = _category_names(cells, _own_code(axis.node), numeric, date1904=date1904)
    if source is None:
        names = [str(index + 1) for index in range(count)]
    axis.names = names + [""] * (count - len(names))
    axis.order = list(range(count))
    if _name(axis.node) == "dateAx" and numeric and len(cells) == count:
        dates = [number for number in _numbers(cells) if number is not None]
        if len(dates) == count:
            axis.order.sort(key=lambda index: dates[index])


def _category_names(
    cells: Sequence[_Cell | None], code: str | None, numeric: bool, *, date1904: bool
) -> list[str]:
    if not numeric:
        return [_one_line(cell.text) if cell else "" for cell in cells]
    return [
        ""
        if number is None or cell is None
        else format_value(number, code or cell.code, date1904=date1904)
        for number, cell in zip(_numbers(cells), cells, strict=True)
    ]


# --- Layout ----------------------------------------------------------------


def _text_px(text: str) -> float:
    return text_width(text, _FONT_PX)


@dataclass
class _Layout:
    """The space that the title and the legend leave to the plot."""

    width: int
    height: int
    option: Json = field(default_factory=dict)
    # A label stands above its point, also above the highest one.
    top: int = _MARGIN_PX + 8
    bottom: int = _MARGIN_PX
    left: int = _MARGIN_PX
    right: int = _MARGIN_PX
    label_room: int = 0

    def add_title(self, title: str) -> None:
        room = max(1, self.width - 2 * _MARGIN_PX)
        # The title is bold, and a broken line leaves some room at its end.
        size = _TITLE_FONT_PX * 1.2
        rows = sum(
            math.ceil(max(1.0, text_width(line, size) / room))
            for line in title.split("\n")
        )
        self.option["title"] = {
            "text": title,
            "left": "center",
            "top": _MARGIN_PX // 2,
            "textStyle": {
                "fontSize": _TITLE_FONT_PX,
                "lineHeight": _TITLE_FONT_PX + 4,
                "width": room,
                "overflow": "break",
            },
        }
        self.top += rows * (_TITLE_FONT_PX + 6)

    def add_legend(self, names: Sequence[str], place: str) -> None:
        if not names:
            return
        room = max(1, self.width - 2 * _MARGIN_PX)
        widths = [_text_px(name) + _LEGEND_ICON_PX for name in names]
        aside = place in {"l", "r", "tr"} and (
            len(names) * _LEGEND_ROW_PX <= self.height - self.top - self.bottom
        )
        if aside:
            room = round(self.width * 0.35)
        text_style: Json = {"fontSize": _FONT_PX, "lineHeight": _LINE_PX}
        if max(widths) > room:
            text_style |= {"width": room - _LEGEND_ICON_PX, "overflow": "break"}
        legend: Json = {"data": list(names), "textStyle": text_style}
        self.option["legend"] = legend
        if aside:
            side = "left" if place == "l" else "right"
            legend |= {"orient": "vertical", side: _MARGIN_PX // 2, "top": "middle"}
            taken = round(min(max(widths), room)) + _MARGIN_PX
            if side == "left":
                self.left += taken
            else:
                self.right += taken
            return
        taken = _legend_rows(widths, room) * _LEGEND_ROW_PX + _MARGIN_PX // 2
        if place == "t":
            legend["top"] = self.top
            self.top += taken
        else:
            legend["bottom"] = _MARGIN_PX // 2
            self.bottom += taken

    def add_label_room(self, options: Iterable[Json], *, flat: bool) -> None:
        """Keep the labels that stand right of their points inside the picture."""
        widest = 0.0
        for option in options:
            items = option["data"]
            assert isinstance(items, list)
            for label in (item["label"] for item in items if "label" in item):
                place = label["position"]
                if place == "right" or (flat and place == "outside"):
                    lines = label["formatter"].split("\n")
                    widest = max(widest, *map(_text_px, lines))
        self.label_room = max(self.label_room, round(min(widest, self.width / 4)))

    @property
    def box(self) -> Json:
        return {
            "top": self.top,
            "bottom": self.bottom,
            "left": self.left,
            "right": self.right + self.label_room,
        }


def _legend_rows(widths: Sequence[float], room: float) -> int:
    rows, used = 1, 0.0
    for width in widths:
        if width > room:
            # A name wider than the chart breaks into lines of its own.
            rows += math.ceil(width / room)
            used = 0
        elif used + width > room:
            rows += 1
            used = width
        else:
            used += width
    return rows


def _category_labels(axis: _Axis, layout: _Layout) -> Json:
    """The settings that keep every category name on the axis, when they fit."""
    count = max(1, len(axis.names))
    longest = max(map(_text_px, axis.names), default=0)

    def broken(limit: float) -> Json:
        # ECharts reserves the whole width also for names shorter than it.
        if longest <= limit:
            return {}
        return {"width": round(limit), "overflow": "break"}

    if axis.side == "y":
        room = (layout.height - layout.top - layout.bottom) / count
        label = broken(layout.width * 0.35)
        return {**label, "interval": 0} if room >= _FONT_PX else label
    room = (layout.width - layout.left - layout.right) * 0.9 / count
    words = (_text_px(word) for name in axis.names for word in name.split())
    if max(words, default=0) <= room - 6:
        return {**broken(room), "interval": 0}
    if room >= _FONT_PX:
        return {**broken(layout.height * 0.35), "interval": 0, "rotate": 45}
    return {}


# --- Cartesian charts ------------------------------------------------------


def _geometry(group: _Group) -> list[list[float | None]]:
    """The values that ECharts draws in place of those of the source."""
    rows = (
        _shares(group)
        if group.percent
        else [list(series.values) for series in group.series]
    )
    if not group.stacked or group.kind == "bar":
        return rows
    if group.kind == "area":
        # A blank would drop the areas above it; a zero has no thickness.
        return [[value or 0.0 for value in row] for row in rows]
    # ECharts drops a line above a blank point, so the sums are taken here.
    totals: dict[int, float] = {}
    for row in rows:
        for index, value in enumerate(row):
            if value is not None:
                row[index] = totals[index] = totals.get(index, 0.0) + value
    return rows


def _shares(group: _Group) -> list[list[float | None]]:
    """The values of a 100% stacked group as shares of their category."""
    count = max(len(series.values) for series in group.series)
    totals = [0.0] * count
    for series in group.series:
        for index, value in enumerate(series.values):
            totals[index] += abs(value or 0)
    return [
        [
            None if value is None else value / total if total else 0.0
            for value, total in zip(series.values, totals, strict=False)
        ]
        for series in group.series
    ]


def _shows_symbols(group: _Group, series: _Series) -> bool:
    symbol = _value(series.node, "marker/symbol")
    if symbol is not None:
        return symbol != "none"
    return group.kind == "scatter" or (
        group.kind == "line"
        and (_flag(group.node, "marker") or _find(series.node, "marker") is not None)
    )


def _style(group: _Group, series: _Series, palette: _Palette) -> Json:
    """The type and the colors of a series."""
    shape = _find(series.node, "spPr")
    automatic = palette.automatic(series.index)
    fill, line = palette.fill(shape), palette.fill(_find(shape, "ln"))
    if group.kind == "bar":
        return {"type": "bar", "itemStyle": _box_style(fill or automatic, line)}
    if group.kind == "area":
        color = fill or automatic
        return {
            "type": "line",
            "itemStyle": {"color": color},
            "lineStyle": {"width": 1},
            "areaStyle": {"opacity": 0 if color == _NO_COLOR else 0.7},
        }
    hidden = line == _NO_COLOR
    color = automatic if line is None or hidden else line
    marker = _find(series.node, "marker/spPr")
    symbol = _box_style(
        palette.fill(marker) or color, palette.fill(_find(marker, "ln"))
    )
    if hidden and group.kind == "scatter":
        return {"type": "scatter", "itemStyle": symbol}
    return {
        "type": "line",
        "itemStyle": symbol,
        "lineStyle": {"width": 0 if hidden else 2, "color": color},
    }


def _box_style(color: str, line: str | None) -> Json:
    if line is None or line == _NO_COLOR:
        return {"color": color}
    return {"color": color, "borderColor": line, "borderWidth": 1}


def _point_styles(group: _Group, series: _Series, palette: _Palette) -> dict[int, Json]:
    """The colors that single points set over the color of the series."""
    styles: dict[int, Json] = {}
    if group.kind == "area":
        return styles
    path = "spPr" if group.kind in {"bar", "pie", "doughnut"} else "marker/spPr"
    for point in _all(series.node, "dPt"):
        shape = _find(point, path)
        color = palette.fill(shape)
        if color is not None:
            line = palette.fill(_find(shape, "ln"))
            styles[_count(_value(point, "idx"))] = _box_style(color, line)
    return styles


def _blank_at(values: Sequence[float | None], index: int) -> bool:
    return not 0 <= index < len(values) or values[index] is None


@dataclass(frozen=True)
class _Plot:
    """What every series of the plot area shares."""

    palette: _Palette
    date1904: bool
    span: bool


def _item(
    plot: _Plot,
    group: _Group,
    series: _Series,
    index: int,
    value: float | None,
    base: _Axis,
    *,
    flat: bool,
) -> Json:
    """A point of a series: its geometry and its label."""
    if base.category:
        item: Json = {"value": value}
        category = base.names[index]
    else:
        across = series.x_values[index]
        item = {"value": [across, value]}
        category = format_value(across, base.code, date1904=plot.date1904)
    text = _label_text(series, index, category, None, date1904=plot.date1904)
    if not text or value is None:
        return item
    place = _label_place(series, index)
    if group.kind == "bar":
        position = _bar_position(place, value, flat=flat, stacked=group.stacked)
    else:
        default = "top" if group.kind == "area" else "right"
        position = _POINT_POSITIONS.get(place or "", default)
    return {**item, "label": _label(text, position)}


def _series_option(
    plot: _Plot,
    group: _Group,
    series: _Series,
    geometry: Sequence[float | None],
    base: _Axis,
    *,
    flat: bool,
) -> Json:
    option = _style(group, series, plot.palette)
    symbols = _shows_symbols(group, series)
    styles = _point_styles(group, series, plot.palette)
    items: list[Json] = []
    for index, value in enumerate(geometry):
        item = _item(plot, group, series, index, value, base, flat=flat)
        if index in styles:
            item["itemStyle"] = styles[index]
        # A line alone does not show a point between two blanks.
        if (
            option["type"] == "line"
            and _blank_at(geometry, index - 1)
            and _blank_at(geometry, index + 1)
        ):
            item["symbolSize"] = _SYMBOL_PX
        items.append(item)
    if base.category:
        items += [{"value": None} for _ in range(len(base.order) - len(items))]
        items = [items[index] for index in base.order]
    if group.kind != "bar":
        option["symbolSize"] = _SYMBOL_PX if symbols else 0
    if option["type"] == "line":
        option |= {
            "symbol": "circle",
            "showAllSymbol": True,
            "connectNulls": plot.span,
        }
    return {**option, "data": items}


def _check_log(axis: _Axis, *, across: bool) -> None:
    for series in axis.series:
        numbers = series.x_values if across else series.values
        if any(value is not None and value <= 0 for value in numbers):
            raise _RefusalError("a value of zero or less on a logarithmic axis")


def _starts_off_zero(axis: _Axis, *, across: bool) -> bool:
    """True when Word starts the automatic axis near its data, not at zero."""
    if not across and any(
        group.stacked or group.kind in {"bar", "area"} for group in axis.groups
    ):
        return False
    values = [
        value
        for series in axis.series
        for value in (series.x_values if across else series.values)
        if value is not None
    ]
    if not values or min(values) * max(values) <= 0:
        return False
    sizes = [abs(value) for value in values]
    return max(sizes) - min(sizes) < max(sizes) / 6


def _axis_position(axis: _Axis, taken: set[str]) -> str:
    places = ("bottom", "top") if axis.side == "x" else ("left", "right")
    stated = {"b": "bottom", "t": "top", "l": "left", "r": "right"}.get(
        _value(axis.node, "axPos") or "", ""
    )
    place = stated if stated in places else places[0]
    if place in taken:
        place = places[1 - places.index(place)]
    taken.add(place)
    return place


def _value_scale(axis: _Axis, *, across: bool) -> Json:
    option: Json = {"type": "value"}
    base = _optional_number(axis.node, "scaling/logBase")
    if base is not None:
        if base <= 1:
            raise _RefusalError("a logarithmic axis without a base")
        _check_log(axis, across=across)
        option = {"type": "log", "logBase": base}
    elif _starts_off_zero(axis, across=across):
        option["scale"] = True
    if all(group.percent for group in axis.groups):
        negative = any(
            value < 0 for item in axis.series for value in item.values if value
        )
        option |= {"min": -1 if negative else 0, "max": 1}
    for bound in ("min", "max"):
        limit = _optional_number(axis.node, f"scaling/{bound}")
        if limit is not None:
            option[bound] = limit
    return option


def _inverse(axis: _Axis) -> bool:
    return _value(axis.node, "scaling/orientation") == "maxMin"


def _axis_option(axis: _Axis, layout: _Layout, *, first: bool, place: str) -> Json:
    option: Json = {
        "show": not axis.deleted,
        "position": place,
        "axisLine": {"show": True, "onZero": False},
    }
    if _inverse(axis):
        option["inverse"] = True
    if axis.category:
        option |= {
            "type": "category",
            "data": [axis.names[index] for index in axis.order],
            "axisTick": {"show": False},
            "axisLabel": {
                "show": axis.labelled,
                "lineHeight": _LINE_PX,
                **_category_labels(axis, layout),
            },
        }
        option["boundaryGap"] = any(group.kind != "area" for group in axis.groups)
    else:
        across = axis.side == "x" and axis.groups[0].kind == "scatter"
        option |= _value_scale(axis, across=across)
        if axis.labelled and is_date(axis.code):
            raise _RefusalError("dates on a value axis")
        label = {
            "show": axis.labelled,
            "hideOverlap": True,
            "lineHeight": _LINE_PX,
            "formatter": axis_format(axis.code),
        }
        option |= {"axisLabel": label, "splitLine": {"show": first}}
    title = _one_line(_title_text(_find(axis.node, "title")))
    if title and not axis.deleted:
        option |= {
            "name": title,
            "nameLocation": "middle",
            "nameTextStyle": {"lineHeight": _LINE_PX},
        }
    return option


def _cartesian(
    groups: list[_Group], chart: ET.Element, plot: _Plot, layout: _Layout
) -> Json:
    area = _find(chart, "plotArea")
    assert area is not None
    axes = _Axes(area)
    pairs = [axes.join(group) for group in groups]
    for axis in (*axes.sides["x"], *axes.sides["y"]):
        if axis.category:
            _name_categories(axis, date1904=plot.date1904)
    names = _make_names_distinct(
        [series.name for group in groups for series in group.series]
    )
    free = iter(names)
    drawn: list[Json] = []
    for place, (group, (base, measure)) in enumerate(zip(groups, pairs, strict=True)):
        flat = measure.side == "x"
        options: list[Json] = []
        for series, geometry in zip(group.series, _geometry(group), strict=True):
            option = _series_option(plot, group, series, geometry, base, flat=flat)
            for axis in (base, measure):
                option[f"{axis.side}AxisIndex"] = axes.sides[axis.side].index(axis)
            if group.stacked and group.kind != "line":
                option["stack"] = str(place)
                # A bar stacks each sign apart, an area adds them up.
                option["stackStrategy"] = "samesign" if group.kind == "bar" else "all"
            options.append({**option, "name": next(free)})
        # Word stacks the bars of a category upward, ECharts downward.
        upward = flat and not group.stacked and not _inverse(base)
        drawn += reversed(options) if upward else options
        layout.add_label_room(options, flat=flat)
    _add_legend(chart, names, layout)
    result: Json = {}
    for side, members in axes.sides.items():
        taken: set[str] = set()
        result[f"{side}Axis"] = [
            _axis_option(
                axis, layout, first=number == 0, place=_axis_position(axis, taken)
            )
            for number, axis in enumerate(members)
        ]
    grid = {**layout.box, "outerBoundsMode": "same", "outerBoundsContain": "all"}
    return {**result, "grid": grid, "series": drawn}


# --- Round charts ----------------------------------------------------------


def _round(group: _Group, chart: ET.Element, plot: _Plot, layout: _Layout) -> Json:
    # A pie shows its first series only, as Word does.
    rings = group.series if group.kind == "doughnut" else group.series[:1]
    count = max(len(series.values) for series in rings)
    source = next((series.categories for series in rings if series.categories), None)
    names = [str(index + 1) for index in range(count)]
    if source:
        names = _category_names(
            source.cells, None, source.numeric, date1904=plot.date1904
        )
        names += [""] * (count - len(names))
    distinct = _make_names_distinct(names)
    slices = [_slices(group, series, names, distinct, plot) for series in rings]
    labels = [
        str(label["formatter"])
        for ring in slices
        for label in (item["label"] for item in ring)
        if isinstance(label, dict) and label.get("position") == "outside"
    ]
    # A legend at the side would take the room of the labels.
    _add_legend(chart, distinct, layout, below=bool(labels))
    hole = (_optional_number(group.node, "holeSize") or 50) / 100
    outer = _pie_radius(labels, layout) if group.kind == "pie" else 0.9
    inner = outer * hole if group.kind == "doughnut" else 0.0
    step = (outer - inner) / len(rings)
    start = 90 - (_optional_number(group.node, "firstSliceAng") or 0)
    drawn: list[Json] = []
    for number, (series, data) in enumerate(zip(rings, slices, strict=True)):
        radius = (inner + step * number, inner + step * (number + 1))
        drawn.append(
            {
                "type": "pie",
                "name": series.name,
                "radius": [f"{share * 100:.4g}%" for share in radius],
                "startAngle": start,
                "data": data,
                **layout.box,
            }
        )
    return {"series": drawn}


def _pie_radius(labels: Sequence[str], layout: _Layout) -> float:
    """The radius as a share of the half side that leaves room for the labels."""
    width = layout.width - layout.left - layout.right
    height = layout.height - layout.top - layout.bottom
    words = [_text_px(word) for label in labels for word in label.split()]
    longest = max(map(_text_px, labels), default=0)
    label_px = max(max(words, default=0), min(longest, width * 0.25))
    free = width - 2 * (label_px + _PIE_LINE_PX) if labels else width
    return min(0.75 if labels else 0.9, max(0.25, free / max(1, min(width, height))))


def _slices(
    group: _Group,
    series: _Series,
    names: Sequence[str],
    distinct: Sequence[str],
    plot: _Plot,
) -> list[Json]:
    if any(value is not None and value < 0 for value in series.values):
        raise _RefusalError("a negative slice")
    total = sum(value or 0 for value in series.values)
    if not total:
        raise _RefusalError("no slice above zero")
    styles = _point_styles(group, series, plot.palette)
    slices: list[Json] = []
    for index, value in enumerate(series.values):
        share = None if value is None else value / total
        text = _label_text(series, index, names[index], share, date1904=plot.date1904)
        outside = group.kind == "pie" and _label_place(series, index) in {
            None,
            "bestFit",
            "outEnd",
        }
        slices.append(
            {
                "name": distinct[index],
                "value": value,
                "itemStyle": styles.get(
                    index, {"color": plot.palette.automatic(index)}
                ),
                "label": _label(text, "outside" if outside else "inside")
                if text
                else {"show": False},
                "labelLine": {"show": bool(text) and outside},
            }
        )
    return slices


# --- Chart -----------------------------------------------------------------


def _title_text(title: ET.Element | None) -> str:
    text = _rich_text(_find(title, "tx/rich"))
    cells = _all(title, "tx/strRef/strCache/pt/v")
    return text or " ".join(cell.text or "" for cell in cells).strip()


def _chart_title(chart: ET.Element) -> str:
    title = _find(chart, "title")
    text = _title_text(title)
    if text or _flag(chart, "autoTitleDeleted"):
        return text
    # Word titles a chart of one series by the name of the series.
    if title is None and _find(chart, "autoTitleDeleted") is None:
        return ""
    nodes = _all(chart, "plotArea/*/ser")
    if len(nodes) != 1:
        return ""
    cells = _all(nodes[0], "tx/strRef/strCache/pt/v") or _all(nodes[0], "tx/v")
    return _one_line(" ".join(cell.text or "" for cell in cells))


def _add_legend(
    chart: ET.Element, names: Sequence[str], layout: _Layout, *, below: bool = False
) -> None:
    legend = _find(chart, "legend")
    if legend is None:
        return
    deleted = {
        _count(_value(entry, "idx"))
        for entry in _all(legend, "legendEntry")
        if _flag(entry, "delete")
    }
    shown = [name for index, name in enumerate(names) if index not in deleted]
    layout.add_legend(shown, "b" if below else _value(legend, "legendPos") or "r")


def _stated_points(node: ET.Element) -> int:
    """The length of the point list that this element of a cache asks for."""
    stated = _value(node, "ptCount")
    if stated is not None:
        return _count(stated)
    # Without a count, the highest `idx` sets the length.
    indexes = (_count(point.get("idx")) for point in _all(node, "pt"))
    return max(indexes, default=-1) + 1


def _option(
    root: ET.Element, title: str, palette: _Palette, width: int, height: int
) -> Json:
    chart = _find(root, "chart")
    area = _find(chart, "plotArea")
    if chart is None or area is None:
        raise _RefusalError("no plot area")
    if sum(map(_stated_points, root.iter())) > _MAX_POINTS:
        raise _RefusalError("too many points")
    groups = _read_groups(area)
    layout = _Layout(width, height)
    if title:
        layout.add_title(title)
    plot = _Plot(
        palette=palette,
        date1904=_flag(root, "date1904"),
        span=_value(chart, "dispBlanksAs") == "span",
    )
    if any(group.kind in _ROUND.values() for group in groups):
        if len(groups) > 1:
            raise _RefusalError("a pie beside another type")
        option = _round(groups[0], chart, plot, layout)
    else:
        option = _cartesian(groups, chart, plot, layout)
    return {"backgroundColor": "#fff", **layout.option, **option}


def read_chart(
    archive: ZipFile,
    part: str,
    width: int,
    height: int,
    *,
    document: str = _DOCUMENT,
) -> WordChart:
    """Read a chart part of a Word file for a picture of this size, in pixels.

    The option is None when the part is unreadable, holds no cached values, or
    holds a chart type outside the bar, line, area, pie, doughnut, and scatter
    types. The title stays when it is readable.
    """
    root = _read_xml(archive, part)
    chart = _find(root, "chart")
    if root is None or chart is None:
        return WordChart(None, None)
    title = _chart_title(chart)
    palette = _Palette(
        _related(archive, document, "theme"),
        _related(archive, part, "themeOverride"),
        _find(root, "clrMapOvr"),
    )
    try:
        option = _option(root, title, palette, width, height)
    except _RefusalError:
        option = None
    return WordChart(_one_line(title) or None, option)
