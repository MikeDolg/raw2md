"""The bundled conversion engine raw2md-engine, for pdf files.

The engine is the copy of marker bundled as `raw2md_engine`. It runs as a
library: the model dictionary loads once per engine and serves the whole
queue. Its LLM pass (`use_llm`) stays off. Every engine import is lazy, so the
fast test layer never loads a model.

Under `mark_pages` the output is paginated and the separators become page
marks. The marks carry page boundaries through cleaning, which rewrites and
drops lines, so a line-index map would be stale by inspection. Under
`debug_dir` a successful conversion keeps the render HTML and the block tree.

The weights download before the first model load, only when the folder lacks
a file of the pinned revision. The engine and the download print progress to
stdout/stderr; a call captures it so the progress bars stay intact. The engine
breaks on non-ASCII paths, so such a source is copied into the ASCII temp
folder first.
"""

from __future__ import annotations

import re
import shutil
import tempfile
from collections.abc import Callable
from importlib.util import find_spec
from pathlib import Path
from typing import Any, TextIO

from raw2md import paths
from raw2md.engines import weights
from raw2md.engines.base import (
    ConversionError,
    ConversionResult,
    ConvertOptions,
    Engine,
    media_path,
)
from raw2md.header import DEFAULT_ENGINE, ConversionMethod
from raw2md.keywords import default_keywords
from raw2md.mdtext.pages import page_mark
from raw2md.progress import capture_engine_output
from raw2md.temp import remove_tree

# The tail of the engine's `{<page-id>}<separator>` line. The default separator
# (dashes) reads as a thematic break the body may carry itself.
_PAGE_SEPARATOR = "<!-- raw2md-page-break -->"

# The engine's pagination line: its 0-based page id, then the separator above.
_PAGE_BREAK_RE = re.compile(r"^\{(\d+)\}" + re.escape(_PAGE_SEPARATOR) + r"$")

_ENGINE_DEBUG_DIR = "engine"
_BLOCKS_FILE = "blocks.json"
_RENDER_FILE = "render.html"
# The engine writes the block tree into `<folder>/<pdf stem>/`. A fixed
# folder for it keeps a stem from colliding with the two kept file names.
_BLOCKS_STAGING_DIR = "staging"


class BundledEngine(Engine):
    """raw2md-engine conversion for .pdf files.

    `temp_root` is used only for a non-ASCII source path. `cuda` False forces
    CPU. `log_stream` receives the engine output; without it the output is
    discarded. `recognition_batch_size` None leaves the engine's device default.
    `caption_labels` None takes the section of the shipped keywords.yaml.
    """

    def __init__(
        self,
        temp_root: Path,
        *,
        cuda: bool = True,
        log_stream: TextIO | None = None,
        recognition_batch_size: int | None = None,
        caption_labels: tuple[str, ...] | None = None,
    ) -> None:
        self._temp_root = temp_root
        self._cuda = cuda
        self._log_stream = log_stream
        self._recognition_batch_size = recognition_batch_size
        self._caption_labels = (
            default_keywords().caption_labels
            if caption_labels is None
            else caption_labels
        )
        self._models: dict[str, Any] | None = None

    @property
    def method(self) -> ConversionMethod:
        return ConversionMethod.BUNDLED

    @property
    def extensions(self) -> frozenset[str]:
        return frozenset({"pdf"})

    def available(self) -> bool:
        """True when the engine copy is importable (no model load here)."""
        return find_spec("raw2md_engine") is not None

    def convert(
        self, source: Path, media_dir: Path, options: ConvertOptions
    ) -> ConversionResult:
        """Convert a .pdf to Markdown via the engine library.

        Raises `ConversionError` when the engine is absent or conversion fails.
        """
        if not self.available():
            raise ConversionError(f"{DEFAULT_ENGINE} is not installed")

        engine_dir = (
            None if options.debug_dir is None else options.debug_dir / _ENGINE_DEBUG_DIR
        )
        work_source, cleanup = self._prepare_ascii_input(source)
        try:
            if self._models is None:
                self._ensure_weights(options.on_phase)
                if options.on_phase is not None:
                    options.on_phase("loading models")
            with capture_engine_output(self._log_stream, on_phase=options.on_phase):
                models = self._load_models()
                text, images, html = self._run_engine(
                    work_source,
                    models,
                    options.extract_media,
                    options.mark_pages,
                    None if engine_dir is None else engine_dir / _BLOCKS_STAGING_DIR,
                    options.on_phase,
                )
            media = (
                self._save_images(images, media_dir) if options.extract_media else ()
            )
            source_pages = self._count_pages(work_source)
            if engine_dir is not None:
                _keep_engine_debug(engine_dir, work_source, html)
        except ConversionError:
            _drop_engine_debug(engine_dir)
            raise
        except Exception as exc:
            _drop_engine_debug(engine_dir)
            raise ConversionError(_failure_reason(source, exc)) from exc
        finally:
            cleanup()

        return ConversionResult(body=text, media=media, source_pages=source_pages)

    def _count_pages(self, source: Path) -> int | None:
        """Page count of the pdf fed to the engine, so a djvu gets one too.

        A failed count skips the density check instead of failing a successful
        conversion.
        """
        from raw2md.engines import pdfium

        try:
            return pdfium.count_pages(source)
        except (RuntimeError, OSError):
            return None

    def _ensure_weights(self, on_phase: Callable[[str], None] | None) -> None:
        """Download the missing weights into the log, under their own phase.

        The download runs outside the phase sniffer: its progress lines would
        relabel the bar as an engine phase.
        """
        weights_dir = paths.models_dir()
        missing = weights.missing_files(weights_dir)
        if not missing:
            return
        if on_phase is not None:
            on_phase("weights")
        try:
            with capture_engine_output(self._log_stream):
                weights.fetch(weights_dir, missing)
        except weights.WeightsError as exc:
            raise ConversionError(str(exc)) from exc

    def _load_models(self) -> dict[str, Any]:
        """Load and cache the engine model dictionary (the heavy step)."""
        models = self._models
        if models is None:
            from raw2md_engine.marker.models import create_model_dict

            # device=None lets the engine auto-detect the GPU; "cpu" forces CPU.
            device = None if self._cuda else "cpu"
            models = create_model_dict(
                device=device, weights_dir=str(paths.models_dir())
            )
            self._models = models
        return models

    def _run_engine(
        self,
        source: Path,
        models: dict[str, Any],
        extract_media: bool,
        mark_pages: bool,
        blocks_dir: Path | None,
        on_phase: Callable[[str], None] | None,
    ) -> tuple[str, dict[str, Any], str]:
        """Run the engine on `source`: (markdown, images-by-name, render HTML).

        The converter keeps its default processors and its Markdown renderer.
        With `blocks_dir` the engine writes its block tree there. `on_phase`
        receives the converter's own steps, which print no progress line.
        """
        from raw2md_engine.marker.converters.pdf import PdfConverter
        from raw2md_engine.marker.output import text_from_rendered

        config = _converter_config(
            extract_media,
            mark_pages,
            self._recognition_batch_size,
            blocks_dir,
            self._caption_labels,
        )
        converter = PdfConverter(config=config, artifact_dict=models)
        converter.phase_callback = on_phase
        rendered = converter(str(source))
        text, _ext, images = text_from_rendered(rendered)
        if mark_pages:
            text = _rewrite_page_breaks(text)
        return text, images, rendered.html

    def _save_images(self, images: dict[str, Any], media_dir: Path) -> tuple[str, ...]:
        """Write the engine's in-memory images into `media_dir`, sorted by name.

        Every name is checked before the first write, so a refused name leaves
        no file behind.
        """
        if not images:
            return ()
        targets = [
            (media_path(media_dir, name), image)
            for name, image in sorted(images.items())
        ]
        media_dir.mkdir(parents=True, exist_ok=True)
        names: list[str] = []
        for out, image in targets:
            out.parent.mkdir(parents=True, exist_ok=True)
            image.save(out)
            names.append(out.relative_to(media_dir).as_posix())
        return tuple(names)

    def _prepare_ascii_input(self, source: Path) -> tuple[Path, Callable[[], None]]:
        """Return an ASCII path to feed the engine plus a cleanup callback."""
        absolute = source.resolve()
        if str(absolute).isascii():
            return absolute, lambda: None

        self._temp_root.mkdir(parents=True, exist_ok=True)
        work_dir = Path(tempfile.mkdtemp(prefix="raw2md_engine_", dir=self._temp_root))
        dest = work_dir / f"input{source.suffix.lower()}"
        shutil.copyfile(absolute, dest)
        return dest, lambda: remove_tree(work_dir)


def _converter_config(
    extract_media: bool,
    mark_pages: bool,
    recognition_batch_size: int | None,
    blocks_dir: Path | None,
    caption_labels: tuple[str, ...],
) -> dict[str, Any]:
    """The engine config of one conversion, as marker's command line builds it.

    The engine hands each key to every class that has an attribute of that name.
    An unset option stays out of the dict, so the class default holds. The
    copy reads no keywords.yaml, so the caption words come in the config.
    """
    config: dict[str, Any] = {
        "output_format": "markdown",
        "caption_labels": caption_labels,
    }
    if not extract_media:
        config["extract_images"] = False
    if mark_pages:
        config["paginate_output"] = True
        config["page_separator"] = _PAGE_SEPARATOR
    if recognition_batch_size is not None:
        config["recognition_batch_size"] = recognition_batch_size
    if blocks_dir is not None:
        config["debug_json"] = True
        config["debug_data_folder"] = str(blocks_dir)
    return config


def _keep_engine_debug(engine_dir: Path, work_source: Path, html: str) -> None:
    """Move the block tree up into `engine_dir` and write the render HTML.

    The engine names the block tree's folder after the pdf it read, cut at the
    last dot. A missing tree is a defect of raw2md, not of the source.
    """
    staging = engine_dir / _BLOCKS_STAGING_DIR
    blocks = staging / work_source.name.rsplit(".", 1)[0] / _BLOCKS_FILE
    if not blocks.is_file():
        raise ConversionError(f"{DEFAULT_ENGINE} wrote no {_BLOCKS_FILE}: {blocks}")
    blocks.replace(engine_dir / _BLOCKS_FILE)
    shutil.rmtree(staging)
    (engine_dir / _RENDER_FILE).write_text(html, encoding="utf-8", newline="")


def _drop_engine_debug(engine_dir: Path | None) -> None:
    """Remove a failed conversion's engine snapshots, so none is partial.

    Best effort: a cleanup failure must not replace the conversion error.
    """
    if engine_dir is not None:
        shutil.rmtree(engine_dir, ignore_errors=True)


def _failure_reason(source: Path, exc: Exception) -> str:
    """Name the defect of the input when pdfium proves it.

    The engine reports an unloadable source as its own failure. The engine text
    is kept either way: a failure from elsewhere (out of device memory) must stay
    visible even when the source is also damaged.
    """
    from raw2md.engines import pdfium

    defect = pdfium.read_defect(source)
    if defect is None:
        return f"{DEFAULT_ENGINE} conversion failed: {source.name}: {exc}"
    return f"{source.name}: {defect}; {DEFAULT_ENGINE}: {exc}"


def _rewrite_page_breaks(text: str) -> str:
    """Turn the engine's pagination separators into raw2md page marks.

    Invariant: without the mark lines, the body is the unpaginated render. A
    mark sits directly above the first line of a page, without blanks of its
    own, and only where a block starts. A page that opens mid-block waits for
    the next block; if none follows, the mark goes to the top of the last
    block, so the page stays in the map. A paragraph split by the boundary is
    rejoined. An empty page stacks its mark with the next one; trailing empty
    pages are dropped.
    """
    out: list[str] = []
    pending: list[int] = []
    drop_blank = False
    # Fallback position for a mark that never finds a later block.
    block_start: int | None = None
    pending_has_text = False
    for line in text.split("\n"):
        match = _PAGE_BREAK_RE.match(line)
        if match is not None:
            # The engine numbers pages from 0; raw2md marks and logs count from 1.
            pending.append(int(match.group(1)) + 1)
            drop_blank = True
            continue
        if not line.strip():
            if drop_blank:
                # The blank after the separator; the text's own is in `out`.
                drop_blank = False
                continue
            out.append(line)
            continue
        drop_blank = False
        if pending and _splits_a_paragraph(out):
            # The blank came from pagination: rejoin the paragraph.
            out.pop()
            out[-1] += line
            pending_has_text = True
            continue
        opens_block = not out or not out[-1].strip()
        if opens_block:
            block_start = len(out)
        if pending:
            pending_has_text = True
            if opens_block:
                out.extend(page_mark(page) for page in pending)
                pending.clear()
                pending_has_text = False
        out.append(line)
    if pending and pending_has_text and block_start is not None:
        marks = [page_mark(page) for page in pending]
        out[block_start:block_start] = marks
    # Pagination prepends blanks; strip newlines only, so a first indent stays.
    return "\n".join(out).strip("\n")


def _splits_a_paragraph(out: list[str]) -> bool:
    """True when the last written line is a paragraph awaiting its continuation.

    The engine ends such a line with a space and closes an ordinary paragraph
    without one. Asked only at a page boundary.
    """
    return len(out) >= 2 and not out[-1].strip() and out[-2].endswith(" ")
