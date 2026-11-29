"""The decoder config sets rope_parameters and raises no FutureWarning."""

from __future__ import annotations

import warnings

from raw2md_engine.surya.common.surya.decoder.config import SuryaDecoderConfig


def _build(**kwargs: object) -> SuryaDecoderConfig:
    with warnings.catch_warnings():
        warnings.simplefilter("error", FutureWarning)
        return SuryaDecoderConfig(**kwargs)


def test_default_parameters() -> None:
    config = _build()
    assert config.rope_parameters == {"rope_type": "default", "rope_theta": 10000.0}
    assert config.rope_theta == 10000.0


def test_rope_scaling_with_type_key() -> None:
    config = _build(rope_scaling={"type": "linear", "factor": 2.0}, rope_theta=500.0)
    assert config.rope_parameters == {
        "rope_type": "linear",
        "factor": 2.0,
        "rope_theta": 500.0,
    }


def test_rope_scaling_with_rope_type_key() -> None:
    config = _build(rope_scaling={"rope_type": "yarn", "factor": 4.0})
    assert config.rope_parameters["rope_type"] == "yarn"
    assert config.rope_parameters["factor"] == 4.0
