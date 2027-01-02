"""Tests for the ECharts drawing of a chart as SVG."""

from __future__ import annotations

import xml.etree.ElementTree as ET

import pytest

from raw2md import echarts

SVG = "{http://www.w3.org/2000/svg}"


def _bar_option(**series: object) -> dict[str, object]:
    return {
        "title": {"text": "Расход воды"},
        "legend": {"bottom": 0},
        "xAxis": {"type": "category", "data": ["Май", "June"]},
        "yAxis": {"type": "value"},
        "series": [
            {
                "type": "bar",
                "name": "North",
                "data": [17, 23],
                "label": {"show": True},
                **series,
            }
        ],
    }


def _texts(svg: str) -> list[str]:
    root = ET.fromstring(svg)  # noqa: S314 -- the drawing of the test itself
    return [node.text or "" for node in root.iter(f"{SVG}text")]


def test_chart_is_drawn_as_svg_with_its_labels() -> None:
    svg = echarts.draw(_bar_option(), 640, 380)

    assert svg is not None
    root = ET.fromstring(svg)  # noqa: S314 -- the drawing of the test itself
    assert (root.tag, root.get("width"), root.get("height")) == (
        f"{SVG}svg",
        "640",
        "380",
    )
    texts = _texts(svg)
    for label in ("Расход воды", "Май", "June", "North", "17", "23"):
        assert label in texts


@pytest.mark.parametrize(
    ("form", "labels"),
    [
        (
            {"prefix": "$", "suffix": "", "group": ",", "scale": 1},
            {"-$2,000", "$0", "$2,000"},
        ),
        ({"prefix": "", "suffix": "", "group": "", "scale": 1}, {"-2000", "2000"}),
        (
            {"prefix": "", "suffix": "%", "group": " ", "scale": 100},
            {"-200 000%", "0%", "200 000%"},
        ),
    ],
)
def test_axis_format_object_is_applied(
    form: dict[str, object], labels: set[str]
) -> None:
    option = _bar_option(data=[-2000, 2000])
    option["yAxis"] = {"type": "value", "axisLabel": {"formatter": form}}

    svg = echarts.draw(option, 640, 380)

    assert svg is not None
    assert labels <= set(_texts(svg))


def test_cyrillic_word_that_fits_is_not_broken() -> None:
    word = "Водопотребление"
    option = _bar_option()
    option["xAxis"] = {
        "type": "category",
        "data": [f"{word} города", word],
        "axisLabel": {
            "interval": 0,
            "width": round(echarts.text_width(word, 12)) + 1,
            "overflow": "break",
            "lineHeight": 14,
        },
    }

    svg = echarts.draw(option, 640, 380)

    assert svg is not None
    assert [text.strip() for text in _texts(svg)].count(word) == 2


def test_ideograph_is_wider_than_a_letter() -> None:
    assert echarts.text_width(chr(0x6C34), 10) == 10
    assert echarts.text_width(chr(0x0436), 10) == 6


def test_same_chart_gives_the_same_svg() -> None:
    first = echarts.draw(_bar_option(), 640, 380)
    second = echarts.draw(_bar_option(), 640, 380)

    assert first == second


def test_new_sandbox_gives_the_same_svg(monkeypatch: pytest.MonkeyPatch) -> None:
    first = echarts.draw(_bar_option(), 640, 380)
    monkeypatch.setattr(echarts, "_context", None)
    monkeypatch.setattr(echarts, "_runtime", None)

    assert echarts.draw(_bar_option(), 640, 380) == first


def test_label_shaped_like_a_generated_name_is_kept() -> None:
    svg = echarts.draw(_bar_option(name="zr7-cls-9"), 640, 380)

    assert svg is not None
    assert "zr7-cls-9" in _texts(svg)


@pytest.mark.parametrize(
    "option",
    [
        # A series on a pair of axes that the option does not declare.
        {"series": [{"type": "bar", "data": [1]}]},
        # A series type that the common build does not hold.
        {"series": [{"type": "radar", "data": [{"value": [1, 2]}]}]},
        {},
        # Not a JSON number.
        _bar_option(data=[float("nan")]),
    ],
)
def test_option_that_draws_nothing_gives_none(option: dict[str, object]) -> None:
    assert echarts.draw(option, 640, 380) is None
    # The sandbox works on after a refusal.
    assert echarts.draw(_bar_option(), 640, 380) is not None


def test_chart_past_the_sandbox_memory_gives_none() -> None:
    assert echarts.draw(_bar_option(data=[1] * 500_000), 640, 380) is None
    assert echarts.draw(_bar_option(), 640, 380) is not None
