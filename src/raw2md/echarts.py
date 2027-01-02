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

# The sandbox has no timers, and ECharts only needs the names to exist. The
# clock stands still: ECharts measures its text otherwise on a slow machine.
_INSTALL_TIMERS = """
globalThis.setTimeout = function () { return 0; };
globalThis.clearTimeout = function () {};
globalThis.Date = class extends Date {
  constructor(...parts) { super(...(parts.length ? parts : [0])); }
  static now() { return 0; }
};
'installed';
"""

# The sandbox has no fonts, and ECharts gives every character outside ASCII the
# width of one ideograph, so it breaks a Cyrillic word that fits. The family of
# a text without ideographs therefore gives that probe the width of a letter.
# `text_width` holds the same widths: the caller and ECharts agree on what fits.
_NARROW = "ijlI'.,:;!/|\\ tfr()-[]`"
_WIDE = "mwMW%@"
_LETTER = 0.6
_LETTER_FONT = "Arial, sans-serif"
_IDEOGRAPH_FONT = "sans-serif"
_IDEOGRAPH_RE = re.compile("[\u1100-\u11ff\u2e80-\ud7ff\uf900-\ufaff\uff00-\uffef]")
_INSTALL_MEASURE = f"""
globalThis.raw2mdCharWidth = function (char, font) {{
  const code = char.codePointAt(0);
  if (code > 127) return font.includes('Arial') ? {_LETTER} : 1;
  if ({json.dumps(_NARROW)}.includes(char)) return 0.3;
  if ({json.dumps(_WIDE)}.includes(char)) return 0.88;
  return code >= 65 && code <= 90 ? 0.7 : 0.57;
}};
echarts.setPlatformAPI({{
  measureText: function (text, font) {{
    const size = parseFloat((/([\\d.]+)px/.exec(font) || [0, 12])[1]);
    const scale = size * (/bold/.test(font) ? 1.08 : 1);
    let width = 0;
    for (const char of text || '') width += raw2mdCharWidth(char, font || '');
    return {{width: width * scale}};
  }},
}});
'installed';
"""

# `animation` is off because the picture is still: an animated SVG starts from
# an empty frame.
_INSTALL_DRAW = """
globalThis.raw2mdAxisText = function (form, value) {
  const number = Number((Math.abs(value) * form.scale).toPrecision(12));
  const parts = String(number).split('.');
  parts[0] = parts[0].replace(/\\B(?=(\\d{3})+$)/g, form.group);
  const sign = value < 0 && number ? '-' : '';
  return sign + form.prefix + parts.join('.') + form.suffix;
};
globalThis.raw2mdDraw = function (payload, width, height) {
  const option = JSON.parse(payload);
  for (const axis of [option.xAxis, option.yAxis].flat()) {
    const label = axis && axis.axisLabel;
    if (label && typeof label.formatter === 'object') {
      label.formatter = raw2mdAxisText.bind(null, label.formatter);
    }
  }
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
        context.eval(_INSTALL_MEASURE)
        context.eval(_INSTALL_DRAW)
        _context = context
    return _context


def text_width(text: str, size: float) -> float:
    """The width of a text in the drawing, in pixels, for a font of this size."""
    wide = 1.0 if _IDEOGRAPH_RE.search(text) else _LETTER
    width = 0.0
    for char in text:
        if not char.isascii():
            width += wide
        elif char in _NARROW:
            width += 0.3
        elif char in _WIDE:
            width += 0.88
        else:
            width += 0.7 if char.isupper() else 0.57
    return width * size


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

    JSON carries no function, so the `axisLabel.formatter` of a value axis may
    be an object with `prefix`, `suffix`, `group` (the thousands separator),
    and `scale` (the factor of the shown number). A text of several lines
    needs a `lineHeight`: ECharts takes the default from a width.

    None when the chart is not drawn: ECharts refuses the option, runs out of
    the time or memory of the sandbox, or leaves the picture blank.
    """
    # Lazy: `wasmtime` costs more than the rest of the start-up together.
    from quickjs_rs import JSError, MemoryLimitError
    from quickjs_rs import TimeoutError as SandboxTimeout
    from wasmtime import Trap

    text = json.dumps(option, ensure_ascii=False)
    family = _IDEOGRAPH_FONT if _IDEOGRAPH_RE.search(text) else _LETTER_FONT
    payload = json.dumps(json.dumps({"textStyle": {"fontFamily": family}, **option}))
    sandbox = _sandbox()
    try:
        svg = str(sandbox.eval(f"raw2mdDraw({payload}, {width:d}, {height:d})"))
    except (JSError, MemoryLimitError, SandboxTimeout, Trap):
        return None
    # A series type the build does not hold draws the background alone.
    if "<path" not in svg and "<text" not in svg:
        return None
    return _renumber(svg)
