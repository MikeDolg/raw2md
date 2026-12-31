"""The check of a page whose old OCR layer the provider may strip."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from ._helpers import Loader


@pytest.mark.parametrize(("level", "layer"), [(0, False), (1, False), (2, True)])
def test_image_deep_in_forms_does_not_fill_the_page(
    engine: Loader, monkeypatch: pytest.MonkeyPatch, level: int, layer: bool
) -> None:
    module = engine("marker.providers.pdf")
    raw = module.pdfium_c
    monkeypatch.setattr(raw, "FPDFTextObj_GetTextRenderMode", lambda obj: 0)
    monkeypatch.setattr(raw, "FPDFTextObj_GetFont", lambda obj: None)
    monkeypatch.setattr(raw, "FPDFFont_GetIsEmbedded", lambda font: 1)
    bounds = (0.0, 0.0, 600.0, 800.0)
    objects = [
        SimpleNamespace(type=raw.FPDF_PAGEOBJ_TEXT, level=0),
        SimpleNamespace(
            type=raw.FPDF_PAGEOBJ_IMAGE, level=level, get_bounds=lambda: bounds
        ),
    ]
    page = SimpleNamespace(
        get_bbox=lambda: bounds, get_objects=lambda **kwargs: iter(objects)
    )
    provider = SimpleNamespace(
        strip_existing_ocr=True,
        image_threshold=module.PdfProvider.image_threshold,
        _get_fontname=lambda font: "Invented-Roman",
    )

    document = SimpleNamespace(get_page=lambda page_id: page)
    assert module.PdfProvider.check_page(provider, 0, document) is layer
