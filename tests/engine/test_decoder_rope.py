"""The decoder config sets rope_parameters and raises no FutureWarning."""

from __future__ import annotations

import warnings

import pytest
import transformers.configuration_utils  # noqa: F401  # loads before the torch block, which breaks its probes

from ._helpers import Loader


@pytest.fixture
def build(engine: Loader):  # type: ignore[no-untyped-def]  # returns a local builder
    config_class = engine("surya.common.surya.decoder.config").SuryaDecoderConfig

    def make(**kwargs: object):  # type: ignore[no-untyped-def]  # the config class is untyped
        with warnings.catch_warnings():
            warnings.simplefilter("error", FutureWarning)
            return config_class(**kwargs)

    return make


def test_default_parameters(build) -> None:  # type: ignore[no-untyped-def]  # fixture
    config = build()
    assert config.rope_parameters == {"rope_type": "default", "rope_theta": 10000.0}
    assert config.rope_theta == 10000.0


def test_rope_scaling_with_type_key(build) -> None:  # type: ignore[no-untyped-def]  # fixture
    config = build(rope_scaling={"type": "linear", "factor": 2.0}, rope_theta=500.0)
    assert config.rope_parameters == {
        "rope_type": "linear",
        "factor": 2.0,
        "rope_theta": 500.0,
    }


def test_rope_scaling_with_rope_type_key(build) -> None:  # type: ignore[no-untyped-def]  # fixture
    config = build(rope_scaling={"rope_type": "yarn", "factor": 4.0})
    assert config.rope_parameters["rope_type"] == "yarn"
    assert config.rope_parameters["factor"] == 4.0


def test_nested_rope_theta_is_kept(build) -> None:  # type: ignore[no-untyped-def]  # fixture
    config = build(
        rope_scaling={"rope_type": "linear", "factor": 2.0, "rope_theta": 250.0},
        rope_theta=500.0,
    )
    assert config.rope_parameters["rope_theta"] == 250.0


def test_null_rope_parameters_fall_back_to_default(build) -> None:  # type: ignore[no-untyped-def]  # fixture
    config = build(rope_parameters=None)
    assert config.rope_parameters == {"rope_type": "default", "rope_theta": 10000.0}
