"""Chart parts of a Word file, built from invented data for the tests."""

from __future__ import annotations

import io
from collections.abc import Sequence
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile

CHART_NS = "http://schemas.openxmlformats.org/drawingml/2006/chart"
STRICT_CHART_NS = "http://purl.oclc.org/ooxml/drawingml/chart"
DRAWING_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
RELATIONS_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
OFFICE_RELATION = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PART = "word/charts/chart1.xml"

CATEGORY_AXES = (
    '<c:catAx><c:axId val="1"/><c:delete val="0"/><c:axPos val="b"/></c:catAx>'
    '<c:valAx><c:axId val="2"/><c:delete val="0"/><c:axPos val="l"/></c:valAx>'
)
BAR_AXES = (
    '<c:catAx><c:axId val="1"/><c:delete val="0"/><c:axPos val="l"/></c:catAx>'
    '<c:valAx><c:axId val="2"/><c:delete val="0"/><c:axPos val="b"/></c:valAx>'
)
SCATTER_AXES = (
    '<c:valAx><c:axId val="1"/><c:delete val="0"/><c:axPos val="b"/></c:valAx>'
    '<c:valAx><c:axId val="2"/><c:delete val="0"/><c:axPos val="l"/></c:valAx>'
)
SHOW_VALUES = '<c:dLbls><c:showVal val="1"/></c:dLbls>'
LEGEND = '<c:legend><c:legendPos val="b"/></c:legend>'


def points(values: Sequence[object], count: int | None = None) -> str:
    """The cached points; a None value leaves its `idx` out."""
    stated = len(values) if count is None else count
    return f'<c:ptCount val="{stated}"/>' + "".join(
        f'<c:pt idx="{index}"><c:v>{escape(str(value))}</c:v></c:pt>'
        for index, value in enumerate(values)
        if value is not None
    )


def numbers(
    values: Sequence[object], code: str = "General", count: int | None = None
) -> str:
    return (
        "<c:numRef><c:f>Sheet1!$B$2:$B$9</c:f><c:numCache>"
        f"<c:formatCode>{escape(code)}</c:formatCode>{points(values, count)}"
        "</c:numCache></c:numRef>"
    )


def strings(values: Sequence[object]) -> str:
    return (
        "<c:strRef><c:f>Sheet1!$A$2:$A$9</c:f>"
        f"<c:strCache>{points(values)}</c:strCache></c:strRef>"
    )


def series(
    name: str | None,
    values: Sequence[object],
    *,
    index: int = 0,
    categories: Sequence[object] | None = ("A", "B", "C"),
    code: str = "General",
    before: str = "",
    cat: str | None = None,
) -> str:
    """A series of a category chart; `before` goes ahead of its data."""
    title = "" if name is None else f"<c:tx>{strings([name])}</c:tx>"
    if cat is None and categories is not None:
        cat = strings(categories)
    return (
        f'<c:ser><c:idx val="{index}"/><c:order val="{index}"/>{title}{before}'
        + (f"<c:cat>{cat}</c:cat>" if cat else "")
        + f"<c:val>{numbers(values, code)}</c:val></c:ser>"
    )


def xy_series(
    name: str, xs: Sequence[object], ys: Sequence[object], *, before: str = ""
) -> str:
    return (
        f'<c:ser><c:idx val="0"/><c:order val="0"/><c:tx>{strings([name])}</c:tx>'
        f"{before}<c:xVal>{numbers(xs)}</c:xVal><c:yVal>{numbers(ys)}</c:yVal></c:ser>"
    )


def group(
    kind: str, *content: str, settings: str = "", axes: tuple[int, int] | None = (1, 2)
) -> str:
    """One chart type of the plot area."""
    ids = "".join(f'<c:axId val="{axis}"/>' for axis in axes or ())
    return f"<c:{kind}>{settings}{''.join(content)}{ids}</c:{kind}>"


def title(text: str) -> str:
    return (
        "<c:title><c:tx><c:rich><a:bodyPr/><a:p><a:r>"
        f"<a:t>{escape(text)}</a:t></a:r></a:p></c:rich></c:tx></c:title>"
    )


def chart(
    plot: str, *, head: str = "", tail: str = LEGEND, namespace: str = CHART_NS
) -> str:
    """The chart part; `head` holds the title and `tail` the legend."""
    return (
        f'<c:chartSpace xmlns:c="{namespace}" xmlns:a="{DRAWING_NS}">'
        f'<c:date1904 val="0"/><c:chart>{head}<c:plotArea><c:layout/>{plot}'
        f"</c:plotArea>{tail}</c:chart></c:chartSpace>"
    )


def solid(color: str) -> str:
    return f"<a:solidFill>{color}</a:solidFill>"


def theme(root: str = "theme", **colors: str) -> str:
    scheme = "".join(
        f'<a:{name}><a:srgbClr val="{value}"/></a:{name}>'
        for name, value in colors.items()
    )
    scheme = f'<a:clrScheme name="Test">{scheme}</a:clrScheme>'
    if root == "theme":
        scheme = f"<a:themeElements>{scheme}</a:themeElements>"
    return f'<a:{root} xmlns:a="{DRAWING_NS}">{scheme}</a:{root}>'


def relation(kind: str, target: str) -> str:
    return (
        f'<Relationships xmlns="{RELATIONS_NS}"><Relationship Id="rId1" '
        f'Type="{OFFICE_RELATION}/{kind}" Target="{target}"/></Relationships>'
    )


def archive(chart_part: str | bytes, **parts: str) -> ZipFile:
    """A file with the chart part; `parts` are added by their path."""
    buffer = io.BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as target:
        target.writestr(PART, chart_part)
        for path, content in parts.items():
            target.writestr(path, content)
    return ZipFile(buffer)
