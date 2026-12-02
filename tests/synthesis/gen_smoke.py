"""Write the minimal documents the smoke check converts.

Not the reference corpus: that renders through xelatex, which costs the smoke
environment more than the check. The DOCX carries Cyrillic; the PDF stays Latin,
because the base-14 PDF fonts cannot hold Cyrillic. The DjVu page is the PDF
page rendered to a bitmap and encoded by `c44`.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

from fpdf import FPDF

_PDF_TITLE = "Smoke test document"

# Quality grades a sparse page as a thin text layer; this text is about twice the floor.
_PDF_BODY = [
    "This page carries a real text layer, so the pdf engine reads it without",
    "recognition. The smoke check asks two things of the pipeline: that a",
    "conversion runs end to end on a machine that has no GPU, and that the",
    "result it writes is graded good rather than bad.",
    "",
    "The page therefore holds more text than a single paragraph. A shorter",
    "page would be reported as a thin text layer, and the check would then",
    "fail on a conversion that in fact succeeded. Every line here is plain",
    "prose, because the point is the pipeline itself rather than any one",
    "cleaning rule; the reference corpus covers those.",
]

_DOCX_MARKDOWN = """# Installation check

The document checks that the installed tool converts a whole file: the
heading, the paragraph, and the list reach the result.

- first item
- second item
"""

_DJVU_RENDER_SCALE = 2.0
_LEFT_MARGIN = 72.0
_TITLE_BASELINE = 100.0
_BODY_BASELINE = 140.0
_BODY_LEADING = 18.0


def write_pdf(path: Path) -> Path:
    """Write a one-page born-digital PDF to *path*."""
    path.parent.mkdir(parents=True, exist_ok=True)
    document = FPDF(unit="pt", format="A4")
    document.add_page()
    document.set_font("Helvetica", size=18)
    document.text(_LEFT_MARGIN, _TITLE_BASELINE, _PDF_TITLE)
    document.set_font("Helvetica", size=11)
    baseline = _BODY_BASELINE
    for line in _PDF_BODY:
        document.text(_LEFT_MARGIN, baseline, line)
        baseline += _BODY_LEADING
    document.output(str(path))
    return path


def write_djvu(path: Path) -> Path:
    """Write a one-page DjVu to *path*: the smoke PDF page, encoded by `c44`."""
    import pypdfium2  # only the djvu kind needs it, and the other kinds run without it

    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as work:
        pdf_path = write_pdf(Path(work) / "page.pdf")
        ppm_path = Path(work) / "page.ppm"
        pdf = pypdfium2.PdfDocument(str(pdf_path))
        try:
            image = pdf[0].render(scale=_DJVU_RENDER_SCALE).to_pil().convert("RGB")
        finally:
            pdf.close()
        image.save(ppm_path, format="PPM")
        result = subprocess.run(
            ["c44", str(ppm_path), str(path)],
            capture_output=True,
            text=True,
            check=False,  # returncode checked below
        )
    if result.returncode != 0:
        raise RuntimeError(f"c44 failed for {path.name}:\n{result.stderr}")
    return path


def write_docx(path: Path) -> Path:
    """Write a one-page DOCX to *path* through pandoc."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as work:
        source = Path(work) / "page.md"
        source.write_text(_DOCX_MARKDOWN, encoding="utf-8")
        result = subprocess.run(
            ["pandoc", str(source), "--output", str(path)],
            capture_output=True,
            text=True,
            check=False,  # returncode checked below
        )
    if result.returncode != 0:
        raise RuntimeError(f"pandoc failed for {path.name}:\n{result.stderr}")
    return path


_WRITERS: dict[str, Callable[[Path], Path]] = {
    "pdf": write_pdf,
    "docx": write_docx,
    "djvu": write_djvu,
}


def main(argv: list[str] | None = None) -> int:
    """Write one smoke input: ``gen_smoke.py pdf|docx|djvu OUTPUT``."""
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2 or args[0] not in _WRITERS:
        print("usage: gen_smoke.py pdf|docx|djvu OUTPUT", file=sys.stderr)
        return 2
    target = Path(args[1])
    written = _WRITERS[args[0]](target)
    print(written)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
