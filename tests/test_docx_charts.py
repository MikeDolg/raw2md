"""Tests for the reading of the native charts of a Word file."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import Any

import pytest
from docx_chart_xml import (
    BAR_AXES,
    CATEGORY_AXES,
    LEGEND,
    PART,
    SCATTER_AXES,
    SHOW_VALUES,
    STRICT_CHART_NS,
    archive,
    chart,
    group,
    numbers,
    points,
    relation,
    series,
    solid,
    strings,
    theme,
    title,
    xy_series,
)

from raw2md import echarts
from raw2md.engines import docx_charts
from raw2md.engines.docx_charts import WordChart, read_chart

SIZE = (480, 300)
COLUMNS = '<c:barDir val="col"/><c:grouping val="clustered"/>'
STACKED = '<c:barDir val="col"/><c:grouping val="stacked"/>'
PERCENT = '<c:barDir val="col"/><c:grouping val="percentStacked"/>'
STANDARD = '<c:grouping val="standard"/>'
SECOND_AXES = (
    '<c:catAx><c:axId val="3"/><c:delete val="1"/><c:axPos val="b"/></c:catAx>'
    '<c:valAx><c:axId val="4"/><c:delete val="0"/><c:axPos val="r"/></c:valAx>'
)


def _read(part: str, **parts: str) -> WordChart:
    return read_chart(archive(part, **parts), PART, *SIZE)


def _option(part: str, **parts: str) -> Any:
    option = _read(part, **parts).option
    assert option is not None
    return option


def _columns(*content: str, settings: str = COLUMNS, axes: str = CATEGORY_AXES) -> str:
    return group("barChart", *content, settings=settings) + axes


def _values(item: Any) -> list[object]:
    return [point["value"] for point in item["data"]]


def _labels(item: Any) -> list[str | None]:
    return [point.get("label", {}).get("formatter") for point in item["data"]]


def _texts(part: str) -> list[str]:
    svg = echarts.draw(_option(part), *SIZE)
    assert svg is not None
    root = ET.fromstring(svg)  # noqa: S314 -- the drawing of the test itself
    return [node.text or "" for node in root.iter("{http://www.w3.org/2000/svg}text")]


# --- Types ---


@pytest.mark.parametrize(
    ("kind", "settings", "drawn"),
    [
        ("barChart", COLUMNS, "bar"),
        ("bar3DChart", COLUMNS, "bar"),
        ("lineChart", STANDARD, "line"),
        ("line3DChart", STANDARD, "line"),
        ("areaChart", STANDARD, "line"),
        ("area3DChart", STANDARD, "line"),
    ],
)
def test_category_chart_keeps_its_data(kind: str, settings: str, drawn: str) -> None:
    plot = group(
        kind,
        series("North", [41, 52.5, -63], before=SHOW_VALUES),
        series("South", [14, 25, 36], index=1, before=SHOW_VALUES),
        settings=settings,
    )
    option = _option(chart(plot + CATEGORY_AXES))

    assert [item["type"] for item in option["series"]] == [drawn, drawn]
    assert [item["name"] for item in option["series"]] == ["North", "South"]
    assert [_values(item) for item in option["series"]] == [
        [41, 52.5, -63],
        [14, 25, 36],
    ]
    assert option["xAxis"][0]["data"] == ["A", "B", "C"]
    assert ("areaStyle" in option["series"][0]) == kind.startswith("area")
    texts = _texts(chart(plot + CATEGORY_AXES))
    for text in ("A", "B", "C", "North", "South", "41", "52.5", "-63", "14", "36"):
        assert text in texts


@pytest.mark.parametrize("kind", ["pieChart", "pie3DChart", "doughnutChart"])
def test_round_chart_keeps_its_data(kind: str) -> None:
    labels = (
        '<c:dLbls><c:showVal val="1"/><c:showPercent val="1"/>'
        "<c:separator>; </c:separator></c:dLbls>"
    )
    part = chart(group(kind, series("Share", [11, 22, 67], before=labels), axes=None))
    item = _option(part)["series"][0]

    assert item["type"] == "pie"
    assert [point["name"] for point in item["data"]] == ["A", "B", "C"]
    assert _values(item) == [11, 22, 67]
    assert _labels(item) == ["11; 11%", "22; 22%", "67; 67%"]
    texts = _texts(part)
    for text in ("A", "B", "C", "11; 11%", "67; 67%"):
        assert text in texts


def test_doughnut_keeps_every_ring_and_pie_the_first() -> None:
    rings = (series("Old", [1, 2, 3]), series("New", [4, 5, 6], index=1))

    doughnut = _option(chart(group("doughnutChart", *rings, axes=None)))
    pie = _option(chart(group("pieChart", *rings, axes=None)))

    assert [_values(item) for item in doughnut["series"]] == [[1, 2, 3], [4, 5, 6]]
    assert [_values(item) for item in pie["series"]] == [[1, 2, 3]]


def test_scatter_keeps_both_coordinates() -> None:
    part = chart(
        group(
            "scatterChart",
            xy_series("Head", [10, 20.5, 40], [35, None, 12], before=SHOW_VALUES),
        )
        + SCATTER_AXES
    )
    option = _option(part)

    assert _values(option["series"][0]) == [[10, 35], [20.5, None], [40, 12]]
    assert option["xAxis"][0]["type"] == option["yAxis"][0]["type"] == "value"
    assert {"Head", "35", "12"} <= set(_texts(part))


def test_scatter_without_lines_draws_points() -> None:
    hidden = "<c:spPr><a:ln><a:noFill/></a:ln></c:spPr>"
    lines = group("scatterChart", xy_series("P", [1, 2], [3, 4]))
    dots = group("scatterChart", xy_series("P", [1, 2], [3, 4], before=hidden))

    assert _option(chart(lines + SCATTER_AXES))["series"][0]["type"] == "line"
    assert _option(chart(dots + SCATTER_AXES))["series"][0]["type"] == "scatter"


def test_scatter_with_text_x_numbers_its_points() -> None:
    plot = group("scatterChart", xy_series("P", [1, 2], [3, 4])).replace(
        numbers([1, 2]), strings(["one", "two"])
    )

    option = _option(chart(plot + SCATTER_AXES))

    assert _values(option["series"][0]) == [[1, 3], [2, 4]]


def test_horizontal_bars_turn_the_axes() -> None:
    bars = COLUMNS.replace("col", "bar")
    option = _option(
        chart(
            _columns(
                series("North", [1, 2, 3]),
                series("South", [4, 5, 6], index=1),
                settings=bars,
                axes=BAR_AXES,
            )
        )
    )

    assert option["yAxis"][0]["data"] == ["A", "B", "C"]
    assert option["xAxis"][0]["type"] == "value"
    # Word puts the first series lowest; the legend keeps the source order.
    assert [item["name"] for item in option["series"]] == ["South", "North"]
    assert option["legend"]["data"] == ["North", "South"]


# --- Stacks ---


def test_stacked_bars_share_a_stack() -> None:
    option = _option(
        chart(
            _columns(
                series("North", [1, 2, 3]),
                series("South", [4, 5, 6], index=1),
                settings=STACKED,
            )
        )
    )

    assert len({item["stack"] for item in option["series"]}) == 1
    assert [_values(item) for item in option["series"]] == [[1, 2, 3], [4, 5, 6]]


def test_percent_stack_draws_shares_and_labels_the_values() -> None:
    part = chart(
        _columns(
            series("North", [30, 0, None], before=SHOW_VALUES),
            series("South", [90, 0, 7], index=1, before=SHOW_VALUES),
            settings=PERCENT,
        )
    )
    option = _option(part)

    assert [_values(item) for item in option["series"]] == [
        [0.25, 0, None],
        [0.75, 0, 1],
    ]
    assert [_labels(item) for item in option["series"]] == [
        ["30", "0", None],
        ["90", "0", "7"],
    ]
    assert (option["yAxis"][0]["min"], option["yAxis"][0]["max"]) == (0, 1)
    assert {"100%", "30", "90", "7"} <= set(_texts(part))


def test_stacked_line_runs_over_a_blank_of_the_line_below() -> None:
    plot = group(
        "lineChart",
        series("North", [5, None, 8], before=SHOW_VALUES),
        series("South", [2, 4, -3], index=1, before=SHOW_VALUES),
        settings='<c:grouping val="stacked"/>',
    )
    north, south = _option(chart(plot + CATEGORY_AXES))["series"]

    assert _values(north) == [5, None, 8]
    assert _values(south) == [7, 4, 5]
    assert _labels(south) == ["2", "4", "-3"]


def test_stacked_area_has_no_thickness_at_a_blank() -> None:
    plot = group(
        "areaChart",
        series("North", [5, None, 8], before=SHOW_VALUES),
        series("South", [2, 4, 3], index=1),
        settings='<c:grouping val="stacked"/>',
    )
    north = _option(chart(plot + CATEGORY_AXES))["series"][0]

    assert _values(north) == [5, 0, 8]
    assert _labels(north) == ["5", None, "8"]


# --- Points ---


def test_missing_points_stay_blank() -> None:
    # The points come by `idx`; the last of the five stated ones is absent.
    cat = strings(["A", "B", "C", "D", "E"])
    values = numbers([7, None, 9, None], count=5)
    ser = series("North", [], cat=cat, before=SHOW_VALUES).replace(numbers([]), values)
    item = _option(chart(_columns(ser)))["series"][0]

    assert _values(item) == [7, None, 9, None, None]
    assert _labels(item) == ["7", None, "9", None, None]


def test_error_cell_is_blank() -> None:
    option = _option(chart(_columns(series("North", [7, "#N/A", 9]))))

    assert _values(option["series"][0]) == [7, None, 9]


def test_series_of_blanks_keeps_its_name() -> None:
    option = _option(
        chart(
            _columns(
                series("Empty", [None, None, None]), series("Full", [1, 2, 3], index=1)
            )
        )
    )

    assert [item["name"] for item in option["series"]] == ["Empty", "Full"]
    assert _values(option["series"][0]) == [None, None, None]


def test_lonely_point_of_a_line_gets_a_symbol() -> None:
    bare = '<c:marker><c:symbol val="none"/></c:marker>'
    plot = group(
        "lineChart",
        series("N", [1, None, 2], before=bare, categories="ABC"),
        settings=STANDARD,
    )
    item = _option(chart(plot + CATEGORY_AXES))["series"][0]

    assert item["symbolSize"] == 0
    assert [point.get("symbolSize") for point in item["data"]] == [6, None, 6]


@pytest.mark.parametrize(("mode", "joined"), [("span", True), ("gap", False)])
def test_blank_points_join_only_when_asked(mode: str, joined: bool) -> None:
    plot = group("lineChart", series("N", [1, None, 2]), settings=STANDARD)
    tail = f'{LEGEND}<c:dispBlanksAs val="{mode}"/>'

    item = _option(chart(plot + CATEGORY_AXES, tail=tail))["series"][0]

    assert item["connectNulls"] is joined
    assert _values(item) == [1, None, 2]


# --- Combinations and axes ---


def test_combination_keeps_both_scales() -> None:
    plot = (
        _columns(series("Volume", [500, 600, 700], before=SHOW_VALUES))
        + group(
            "lineChart",
            series("Rate", [0.1, 0.2, 0.35], index=1, code="0%", before=SHOW_VALUES),
            settings=STANDARD,
            axes=(3, 4),
        )
        + SECOND_AXES
    )
    option = _option(chart(plot))
    bars, line = option["series"]

    assert (bars["type"], line["type"]) == ("bar", "line")
    assert (bars["yAxisIndex"], line["yAxisIndex"]) == (0, 1)
    # The deleted second category axis gives way to the first one.
    assert (bars["xAxisIndex"], line["xAxisIndex"]) == (0, 0)
    assert len(option["xAxis"]) == 1
    assert [axis["position"] for axis in option["yAxis"]] == ["left", "right"]
    assert _values(line) == [0.1, 0.2, 0.35]
    assert {"500", "700", "10%", "35%"} <= set(_texts(chart(plot)))


def test_axis_settings_are_kept() -> None:
    scaling = (
        '<c:scaling><c:logBase val="10"/><c:orientation val="maxMin"/>'
        '<c:max val="1000"/><c:min val="1"/></c:scaling>'
    )
    axes = CATEGORY_AXES.replace(
        '<c:valAx><c:axId val="2"/>',
        f'<c:valAx><c:axId val="2"/>{scaling}{title("Flow, m3/h")}',
    )
    axis = _option(chart(_columns(series("N", [5, 50, 500]), axes=axes)))["yAxis"][0]

    assert (axis["type"], axis["logBase"]) == ("log", 10)
    assert (axis["min"], axis["max"], axis["inverse"]) == (1, 1000, True)
    assert axis["name"] == "Flow, m3/h"


def test_deleted_axis_is_hidden() -> None:
    axes = CATEGORY_AXES.replace('<c:delete val="0"/>', "<c:delete/>", 1)
    option = _option(chart(_columns(series("N", [1, 2, 3]), axes=axes)))

    assert option["xAxis"][0]["show"] is False
    assert option["yAxis"][0]["show"] is True


@pytest.mark.parametrize(
    ("values", "near"), [([1005, 1010, 1020], True), ([5, 10, 20], False)]
)
def test_line_axis_starts_near_close_values(values: list[int], near: bool) -> None:
    plot = group("lineChart", series("N", values), settings=STANDARD)

    axis = _option(chart(plot + CATEGORY_AXES))["yAxis"][0]

    assert axis.get("scale", False) is near


# --- Categories ---


def test_date_categories_follow_the_format_and_the_calendar() -> None:
    dates = numbers([45292, 45323, 45352], "dd.mm.yyyy")
    option = _option(chart(_columns(series("N", [1, 2, 3], cat=dates))))

    assert option["xAxis"][0]["data"] == ["01.01.2024", "01.02.2024", "01.03.2024"]


def test_date_axis_sorts_its_points() -> None:
    axes = CATEGORY_AXES.replace("catAx", "dateAx").replace(
        "</c:dateAx>", '<c:numFmt formatCode="mmm yyyy"/></c:dateAx>'
    )
    dates = numbers([45352, 45323, 45292], "dd.mm.yyyy")
    option = _option(chart(_columns(series("N", [30, 20, 10], cat=dates), axes=axes)))

    assert option["xAxis"][0]["data"] == ["Jan 2024", "Feb 2024", "Mar 2024"]
    assert _values(option["series"][0]) == [10, 20, 30]


def test_unknown_date_format_gives_iso() -> None:
    dates = numbers([45292, 45323], "[$-419]mmmm yyyy")
    option = _option(chart(_columns(series("N", [1, 2], cat=dates))))

    assert option["xAxis"][0]["data"] == ["2024-01-01", "2024-02-01"]


def test_numbers_replace_absent_categories() -> None:
    option = _option(chart(_columns(series("N", [7, 8], categories=None))))

    assert option["xAxis"][0]["data"] == ["1", "2"]


def test_category_levels_are_joined() -> None:
    cat = (
        "<c:multiLvlStrRef><c:multiLvlStrCache>"
        '<c:ptCount val="4"/>'
        f"<c:lvl>{points(['Q1', 'Q2', 'Q1', 'Q2'])}</c:lvl>"
        f"<c:lvl>{points(['2023', None, '2024', None])}</c:lvl>"
        "</c:multiLvlStrCache></c:multiLvlStrRef>"
    ).replace('<c:lvl><c:ptCount val="4"/>', "<c:lvl>")
    option = _option(chart(_columns(series("N", [1, 2, 3, 4], cat=cat))))

    assert option["xAxis"][0]["data"] == [
        "2023, Q1",
        "2023, Q2",
        "2024, Q1",
        "2024, Q2",
    ]


# --- Names and titles ---


def test_titles_are_kept() -> None:
    drawn = _read(chart(_columns(series("N", [1, 2, 3])), head=title("Water  use")))

    assert drawn.title == "Water use"
    assert drawn.option is not None
    assert "title" in drawn.option


def test_automatic_title_is_the_name_of_the_single_series() -> None:
    plot = _columns(series("North", [1, 2, 3]))

    assert _read(chart(plot, head="<c:title/>")).title == "North"
    assert _read(chart(plot)).title is None
    deleted = '<c:title/><c:autoTitleDeleted val="1"/>'
    assert _read(chart(plot, head=deleted)).title is None


def test_series_of_one_name_stay_apart() -> None:
    part = chart(
        _columns(
            series("Same", [1, 2, 3]),
            series("Same", [4, 5, 6], index=1),
            series(None, [7, 8, 9], index=2),
        )
    )
    names = [item["name"] for item in _option(part)["series"]]

    assert len(set(names)) == 3
    assert [name.strip("\u200b") for name in names] == ["Same", "Same", "Series3"]


def test_legend_follows_the_source() -> None:
    plot = _columns(series("North", [1]), series("Trend", [2], index=1))
    entry = '<c:legendEntry><c:idx val="1"/><c:delete val="1"/></c:legendEntry>'
    tail = f'<c:legend><c:legendPos val="r"/>{entry}</c:legend>'

    assert _option(chart(plot, tail=tail))["legend"]["data"] == ["North"]
    assert "legend" not in _option(chart(plot, tail=""))


# --- Labels ---


def test_label_formats() -> None:
    linked = '<c:dLbls><c:numFmt formatCode="0" sourceLinked="1"/>'
    own = '<c:dLbls><c:numFmt formatCode="0.0%" sourceLinked="0"/>'
    flag = '<c:showVal val="1"/></c:dLbls>'
    option = _option(
        chart(
            _columns(
                series("N", [0.125], categories="A", code="0.00", before=linked + flag),
                series(
                    "S",
                    [0.125],
                    code="0.00",
                    index=1,
                    before=own + flag,
                    categories="A",
                ),
            )
        )
    )

    assert [_labels(item) for item in option["series"]] == [["0.13"], ["12.5%"]]


def test_labels_of_single_points() -> None:
    labels = (
        '<c:dLbls><c:dLbl><c:idx val="0"/><c:delete val="1"/></c:dLbl>'
        '<c:dLbl><c:idx val="1"/><c:tx><c:rich><a:p><a:r><a:t>peak </a:t></a:r>'
        '<a:fld type="VALUE"><a:t>[VALUE]</a:t></a:fld></a:p></c:rich></c:tx>'
        '<c:showVal val="1"/></c:dLbl>'
        '<c:showVal val="1"/><c:showSerName val="1"/></c:dLbls>'
    )
    option = _option(chart(_columns(series("N", [1, 2, 3], before=labels))))

    assert _labels(option["series"][0]) == [None, "peak 2", "N, 3"]


def test_labels_from_cells() -> None:
    labels = (
        '<c:dLbls><c:extLst><c:ext><c:showDataLabelsRange val="1"/></c:ext>'
        "</c:extLst></c:dLbls>"
    )
    cells = (
        "<c:extLst><c:ext><c:datalabelsRange><c:dlblRangeCache>"
        f"{points(['Mill', 'Farm', 'Town'])}"
        "</c:dlblRangeCache></c:datalabelsRange></c:ext></c:extLst></c:ser>"
    )
    ser = series("N", [1, 2, 3], before=labels).replace("</c:ser>", cells)

    assert _labels(_option(chart(_columns(ser)))["series"][0]) == [
        "Mill",
        "Farm",
        "Town",
    ]


def test_data_table_turns_into_labels() -> None:
    plot = _columns(series("N", [1, 2, 3])) + "<c:dTable/>"

    assert _labels(_option(chart(plot))["series"][0]) == ["1", "2", "3"]


def test_braces_of_a_label_are_drawn_as_they_are() -> None:
    labels = '<c:dLbls><c:showSerName val="1"/></c:dLbls>'
    texts = _texts(chart(_columns(series("{c} {b}", [1], before=labels)), tail=""))

    assert "{c} {b}" in [text.replace("\u200b", "") for text in texts]


# --- Colors ---


def _bar_color(fill: str, **parts: str) -> str:
    shape = f"<c:spPr>{fill}</c:spPr>"
    option = _option(chart(_columns(series("N", [1], before=shape))), **parts)
    return str(option["series"][0]["itemStyle"]["color"])


THEME = {
    "word/_rels/document.xml.rels": relation("theme", "theme/theme1.xml"),
    "word/theme/theme1.xml": theme(accent1="336699", accent2="800000", dk1="101010"),
}


@pytest.mark.parametrize(
    ("fill", "color"),
    [
        (solid('<a:srgbClr val="12AB9F"/>'), "#12ab9f"),
        (solid('<a:sysClr val="window" lastClr="FEFEFE"/>'), "#fefefe"),
        (solid('<a:schemeClr val="accent2"/>'), "#800000"),
        (solid('<a:schemeClr val="tx1"/>'), "#101010"),
        ("", "#336699"),
        ("<a:noFill/>", "transparent"),
        (
            solid('<a:srgbClr val="800000"><a:lumMod val="50000"/></a:srgbClr>'),
            "#400000",
        ),
        (
            solid(
                '<a:srgbClr val="808080"><a:lumMod val="50000"/>'
                '<a:lumOff val="50000"/></a:srgbClr>'
            ),
            "#c0c0c0",
        ),
        (
            solid('<a:srgbClr val="FFFFFF"><a:shade val="50000"/></a:srgbClr>'),
            "#bcbcbc",
        ),
        (solid('<a:srgbClr val="000000"><a:tint val="50000"/></a:srgbClr>'), "#bcbcbc"),
        (
            solid('<a:srgbClr val="0000FF"><a:alpha val="40%"/></a:srgbClr>'),
            "rgba(0,0,255,0.4)",
        ),
    ],
)
def test_series_colors(fill: str, color: str) -> None:
    assert _bar_color(fill, **THEME) == color


def test_theme_of_a_main_part_with_another_name() -> None:
    parts = {
        "word/_rels/main.xml.rels": relation("theme", "theme/theme1.xml"),
        "word/theme/theme1.xml": theme(accent1="336699"),
    }
    source = archive(chart(_columns(series("N", [1]))), **parts)

    option: Any = read_chart(source, PART, *SIZE, document="word/main.xml").option

    assert option is not None
    assert option["series"][0]["itemStyle"]["color"] == "#336699"


def test_office_colors_without_a_theme() -> None:
    assert _bar_color(solid('<a:schemeClr val="accent1"/>')) == "#4472c4"


def test_theme_of_the_chart_goes_first() -> None:
    parts = {
        **THEME,
        "word/charts/_rels/chart1.xml.rels": relation(
            "themeOverride", "../theme/themeOverride1.xml"
        ),
        "word/theme/themeOverride1.xml": theme("themeOverride", accent1="ABCDEF"),
    }

    assert _bar_color(solid('<a:schemeClr val="accent1"/>'), **parts) == "#abcdef"
    assert _bar_color(solid('<a:schemeClr val="accent2"/>'), **parts) == "#800000"


def test_color_of_a_single_point() -> None:
    point = (
        '<c:dPt><c:idx val="1"/><c:spPr>'
        + solid('<a:srgbClr val="FF0000"/>')
        + "</c:spPr></c:dPt>"
    )
    data = _option(chart(_columns(series("N", [1, 2, 3], before=point))))["series"][0][
        "data"
    ]

    assert [item.get("itemStyle") for item in data] == [
        None,
        {"color": "#ff0000"},
        None,
    ]


def test_slices_have_colors_of_their_own() -> None:
    part = chart(group("pieChart", series("Share", [1, 2, 3]), axes=None))
    data = _option(part)["series"][0]["data"]

    assert len({item["itemStyle"]["color"] for item in data}) == 3


# --- Refusals ---

RADAR = group("radarChart", series("N", [1, 2, 3]), settings=STANDARD)
LOG_AXES = CATEGORY_AXES.replace(
    "<c:valAx>", '<c:valAx><c:scaling><c:logBase val="10"/></c:scaling>'
)
NO_CACHE = "<c:numRef><c:f>Sheet1!$B$2:$B$4</c:f></c:numRef>"


@pytest.mark.parametrize(
    "plot",
    [
        pytest.param(RADAR + CATEGORY_AXES, id="unsupported type"),
        pytest.param(
            _columns(series("N", [1, 2, 3])) + RADAR, id="unsupported type in a pair"
        ),
        pytest.param(
            _columns(series("N", [1, 2, 3]))
            + group("pieChart", series("P", [1]), axes=None),
            id="pie beside bars",
        ),
        pytest.param("", id="no type"),
        pytest.param(_columns(), id="no series"),
        pytest.param(
            _columns(series("N", [1, 2, 3]).replace(numbers([1, 2, 3]), NO_CACHE)),
            id="no cached values",
        ),
        pytest.param(
            _columns(series("N", [1], cat=NO_CACHE)), id="no cached categories"
        ),
        pytest.param(
            _columns(series("N", [1]).replace(f"<c:val>{numbers([1])}</c:val>", "")),
            id="no values",
        ),
        pytest.param(_columns(series("N", ["12 kg"])), id="text for a value"),
        pytest.param(_columns(series("N", ["1e999"])), id="infinite value"),
        pytest.param(
            _columns(series("N", [1, 2]).replace('ptCount val="2"', 'ptCount val="1"')),
            id="point outside the count",
        ),
        pytest.param(
            _columns(series("N", [1]).replace('ptCount val="1"', 'ptCount val="-1"')),
            id="negative count",
        ),
        pytest.param(
            _columns(
                series("N", [1]).replace('ptCount val="1"', 'ptCount val="4000000000"')
            ),
            id="too many points",
        ),
        pytest.param(
            _columns(
                series("N", [1])
                .replace('<c:ptCount val="1"/>', "")
                .replace('idx="0"><c:v>1<', 'idx="3999999999"><c:v>1<')
            ),
            id="far point without a count",
        ),
        pytest.param(
            _columns(*(series("N", [1], index=index) for index in range(256))),
            id="too many series",
        ),
        pytest.param(_columns(series("N", [1]), axes=""), id="no axes"),
        pytest.param(
            _columns(series("N", [1, 0]), axes=LOG_AXES), id="zero on a log axis"
        ),
        pytest.param(
            _columns(series("N", [45292], code="dd.mm.yyyy")), id="dates for values"
        ),
        pytest.param(
            group("pieChart", series("P", [5, -1]), axes=None), id="negative slice"
        ),
        pytest.param(group("pieChart", series("P", [0, 0]), axes=None), id="empty pie"),
        pytest.param(
            group("scatterChart", xy_series("P", [1, None], [3, 4])) + SCATTER_AXES,
            id="point without X",
        ),
    ],
)
def test_refused_chart_keeps_its_title(plot: str) -> None:
    drawn = _read(chart(plot, head=title("Demand")))

    assert drawn == WordChart("Demand", None)


def test_part_over_the_size_limit_is_not_read(monkeypatch: pytest.MonkeyPatch) -> None:
    part = chart(_columns(series("N", [1, 2, 3])), head=title("Demand"))
    monkeypatch.setattr(docx_charts, "_MAX_PART_BYTES", len(part) - 1)

    assert _read(part) == WordChart(None, None)


@pytest.mark.parametrize("content", ["<broken", "<other/>", ""])
def test_unreadable_part_gives_nothing(content: str) -> None:
    assert _read(content) == WordChart(None, None)


def test_absent_part_gives_nothing() -> None:
    source = archive(chart(_columns(series("N", [1]))))

    assert read_chart(source, "word/charts/chart9.xml", *SIZE) == WordChart(None, None)


def test_strict_file_is_read() -> None:
    part = chart(_columns(series("N", [1, 2, 3])), namespace=STRICT_CHART_NS)

    assert _values(_option(part)["series"][0]) == [1, 2, 3]
