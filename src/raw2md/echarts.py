"""ECharts itself, drawing a chart as an SVG picture.

The renderer runs in a wasm sandbox over the bundled `echarts.common.min.js`
(Apache ECharts 6.1.0, the npm file byte for byte). The common build holds the
bar, line, pie, and scatter series; it has no radar series.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

    from quickjs_rs import Context, Runtime

_BUNDLE = Path(__file__).with_name("echarts.common.min.js")

# The sandbox has no timers, and ECharts only needs the names to exist.
_INSTALL_TIMERS = """
globalThis.setTimeout = function () { return 0; };
globalThis.clearTimeout = function () {};
'installed';
"""

# `animation` is off because the picture is still: an animated SVG starts from
# an empty frame.
_INSTALL_DRAW = """
globalThis.raw2mdDraw = function (payload, width, height) {
  const option = JSON.parse(payload);
  const chart = echarts.init(null, null, {
    renderer: 'svg', ssr: true, width: width, height: height,
  });
  try {
    chart.setOption(option);
    chart.setOption({animation: false});
    return chart.renderToSVGString();
  } finally {
    chart.dispose();
  }
};
'installed';
"""

# The class and id names ECharts generates. The match takes the context too,
# so a chart label of the same shape stays as it is.
_NAME = re.compile(
    r'(class="|id="|url\(#|^\.)(zr\d+-(?:cls-|[a-z]+-?)\d+)', re.MULTILINE
)

_runtime: Runtime | None = None
_context: Context | None = None


def _sandbox() -> Context:
    """The sandbox with ECharts loaded, built on first use and kept for the process.

    The runtime is held beside the context because the context does not
    outlive it.
    """
    from quickjs_rs import Runtime

    global _runtime, _context  # noqa: PLW0603 -- process-wide sandbox singleton
    if _context is None:
        _runtime = Runtime()
        context = _runtime.new_context()
        context.eval(_INSTALL_TIMERS)
        context.eval(_BUNDLE.read_text(encoding="utf-8"))
        context.eval(_INSTALL_DRAW)
        _context = context
    return _context


def _renumber(svg: str) -> str:
    # ECharts numbers its names from counters that live as long as the sandbox,
    # so the same chart differs from draw to draw.
    names: dict[str, str] = {}

    def replace(match: re.Match[str]) -> str:
        name = names.setdefault(match[2], f"zr-{len(names)}")
        return match[1] + name

    return _NAME.sub(replace, svg)


def draw(option: Mapping[str, object], width: int, height: int) -> str | None:
    """The SVG of the chart that an ECharts `option` describes, in pixels.

    None when the chart is not drawn: ECharts refuses the option, runs out of
    the time or memory of the sandbox, or leaves the picture blank.
    """
    # Lazy: `wasmtime` costs more than the rest of the start-up together.
    from quickjs_rs import JSError, MemoryLimitError
    from quickjs_rs import TimeoutError as SandboxTimeout
    from wasmtime import Trap

    payload = json.dumps(json.dumps(option))
    sandbox = _sandbox()
    try:
        svg = str(sandbox.eval(f"raw2mdDraw({payload}, {width:d}, {height:d})"))
    except (JSError, MemoryLimitError, SandboxTimeout, Trap):
        return None
    # A series type the build does not hold draws the background alone.
    if "<path" not in svg and "<text" not in svg:
        return None
    return _renumber(svg)
