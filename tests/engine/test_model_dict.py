"""The model dictionary holds each model that the converter asks for, and no other."""

from __future__ import annotations

import inspect
import sys
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from ._helpers import Loader

_PREDICTORS = (
    "V4LayoutPredictor",
    "XiaomiRecognitionPredictor",
    "TableTransformerPredictor",
    "DetectionPredictor",
)


class _Predictor:
    """Loads by its constructor or by `load`, as the real predictors do."""

    def __init__(self, device: Any = None, dtype: Any = None) -> None:
        self.device = device
        self.dtype = dtype

    @classmethod
    def load(cls, device: Any = None, dtype: Any = None) -> _Predictor:
        return cls(device, dtype)


@pytest.fixture
def models(engine: Loader, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    # The settings of surya read the device through torch at import.
    settings = ModuleType("raw2md_engine.surya.settings")
    settings.settings = SimpleNamespace(MODEL_DIR=None)  # type: ignore[attr-defined]  # a stand-in module
    monkeypatch.setitem(sys.modules, settings.__name__, settings)
    module = engine("marker.models")
    for name in _PREDICTORS:
        monkeypatch.setattr(module, name, _Predictor)
    return module


def test_model_dict_matches_the_converter(engine: Loader, models: ModuleType) -> None:
    pdf = engine("marker.converters.pdf")
    layout = engine("marker.builders.layout").LayoutBuilder
    steps = (
        layout,
        pdf.LineBuilder,
        pdf.OcrBuilder,
        *pdf.PdfConverter.default_processors,
    )
    wanted = {
        name
        for step in steps
        for name in inspect.signature(step).parameters
        if name.endswith("_model")
    }

    loaded = models.create_model_dict(device="cpu", weights_dir="weights")

    assert set(loaded) == wanted
    assert {model.device for model in loaded.values()} == {"cpu"}
    assert models.surya_settings.MODEL_DIR == "weights"
