"""Tests for the settings.json schema, loader, defaults, and subcommand."""

import json
from pathlib import Path
from typing import Any

import pytest

from raw2md.cleaning import DEFAULT_WITNESS_MIN
from raw2md.paths import settings_file
from raw2md.quality.evaluator import DEFAULT_OK_SCORE
from raw2md.settings import (
    DEFAULT_SETTINGS,
    ModelConfig,
    Settings,
    SettingsError,
    UnknownZoneError,
    default_settings,
    default_settings_text,
    load_settings,
    model_can_serve,
    parse_settings,
    resolve_log_file,
    run_settings_command,
)

# --- Defaults --------------------------------------------------------------


def test_default_settings_parses() -> None:
    settings = default_settings()
    assert settings.models["gemini_api"].access == "gemini_api"
    assert settings.models["gemini_api"].key_env == "GOOGLE_API_KEY"
    assert settings.models["claude_cli"].access == "claude_cli"
    assert settings.models["claude_cli"].command == "claude"
    assert settings.models["claude_cli"].model == "claude-sonnet-5-5"
    assert settings.operations["post"] == frozenset(
        {"claude_cli", "gemini_api", "codex_cli", "openrouter_api"}
    )
    vision = frozenset({"gemini_api", "codex_cli", "openrouter_api"})
    assert settings.operations["inspection"] == vision
    assert settings.operations["ocr"] == vision
    assert settings.log_file is True


def test_default_settings_ships_the_codex_model() -> None:
    model = default_settings().models["codex_cli"]
    assert model.access == "codex_cli"
    assert model.command == "codex"
    assert model.model == "gpt-6.1-terra"
    assert model.cli_timeout_s == 120
    assert model.image_long_side == 1400


def _codex_data(**extra: object) -> dict[str, object]:
    model = {"access": "codex_cli", "command": "c", "model": "x", **extra}
    return {"models": {"m": model}, "operations": {"post": {"allowed": ["m"]}}}


def test_codex_model_accepts_the_image_long_side() -> None:
    parsed = parse_settings(_codex_data(image_long_side=1400))
    assert parsed.models["m"].image_long_side == 1400


def test_image_long_side_defaults_to_none() -> None:
    assert parse_settings(_codex_data()).models["m"].image_long_side is None


@pytest.mark.parametrize("value", [0, -5, 1.5, "big", True])
def test_image_long_side_must_be_a_positive_integer(value: object) -> None:
    with pytest.raises(SettingsError, match="image_long_side"):
        parse_settings(_codex_data(image_long_side=value))


def test_image_long_side_rejected_for_other_access() -> None:
    with pytest.raises(SettingsError, match="openrouter_api access only"):
        parse_settings(_api_model_data(image_long_side=1400))
    with pytest.raises(SettingsError, match="openrouter_api access only"):
        parse_settings(_cli_post_model_data(image_long_side=1400))


def test_default_settings_states_the_request_window() -> None:
    # The template spells out the window, so a reader of settings.json sees it.
    settings = default_settings()
    assert settings.models["gemini_api"].pages_per_request == 8
    assert settings.models["gemini_api"].max_request_bytes == 20971520


def test_default_settings_states_the_cli_timeout() -> None:
    # Spelled out in the template like the request window.
    settings = default_settings()
    assert settings.models["claude_cli"].cli_timeout_s == 120


def test_default_settings_states_the_rpd_reset_zone() -> None:
    # Spelled out in the template like the request window.
    settings = default_settings()
    assert settings.models["gemini_api"].rpd_reset_zone == "America/Los_Angeles"


def test_default_settings_states_no_temperature() -> None:
    # The provider advises against overriding its default for these models.
    assert "temperature" not in DEFAULT_SETTINGS["models"]["gemini_api"]
    assert default_settings().models["gemini_api"].temperature is None


def test_default_settings_leaves_the_engine_knobs_unset() -> None:
    # "default" keeps the engine's device-based batch; "auto" sets no ceiling.
    assert DEFAULT_SETTINGS["raw2md-engine"] == {
        "recognition_batch_size": "default",
        "max_threads": "auto",
    }
    assert default_settings().engine_recognition_batch_size is None
    assert default_settings().engine_max_threads is None


def test_default_text_round_trips() -> None:
    assert json.loads(default_settings_text()) == DEFAULT_SETTINGS


# --- Loading ---------------------------------------------------------------


def test_missing_file_falls_back_to_defaults(tmp_path: Path) -> None:
    assert load_settings(tmp_path / "absent.json") == default_settings()


def test_valid_file_is_loaded(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(default_settings_text(), encoding="utf-8")
    assert load_settings(path).operations["ocr"] == frozenset(
        {"gemini_api", "codex_cli", "openrouter_api"}
    )


def test_malformed_json_raises(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text("{ not json", encoding="utf-8")
    with pytest.raises(SettingsError):
        load_settings(path)


# --- Schema validation -----------------------------------------------------


def test_top_level_must_be_object() -> None:
    with pytest.raises(SettingsError):
        parse_settings([1, 2, 3])


def test_models_required() -> None:
    with pytest.raises(SettingsError):
        parse_settings({"operations": {}})


def test_models_must_be_nonempty() -> None:
    with pytest.raises(SettingsError):
        parse_settings({"models": {}})


def test_unknown_access_rejected() -> None:
    data = {"models": {"m": {"access": "rest", "model": "x"}}}
    with pytest.raises(SettingsError):
        parse_settings(data)


@pytest.mark.parametrize(("old", "new"), [("api", "gemini_api"), ("cli", "claude_cli")])
def test_retired_access_names_the_replacement(old: str, new: str) -> None:
    data = {"models": {"m": {"access": old, "model": "x"}}}
    with pytest.raises(SettingsError, match=f"'{old}' is renamed to '{new}'"):
        parse_settings(data)


def test_codex_model_requires_command() -> None:
    data = {"models": {"m": {"access": "codex_cli", "model": "x"}}}
    with pytest.raises(SettingsError, match="'command'"):
        parse_settings(data)


def test_codex_model_accepts_the_cli_timeout() -> None:
    data = {
        "models": {
            "m": {
                "access": "codex_cli",
                "command": "c",
                "model": "x",
                "cli_timeout_s": 7,
            }
        },
        "operations": {"post": {"allowed": ["m"]}},
    }
    assert parse_settings(data).models["m"].cli_timeout_s == 7


def test_api_model_requires_key_env() -> None:
    data = {"models": {"m": {"access": "gemini_api", "model": "x"}}}
    with pytest.raises(SettingsError):
        parse_settings(data)


def test_cli_model_requires_command() -> None:
    data = {"models": {"m": {"access": "claude_cli", "model": "x"}}}
    with pytest.raises(SettingsError):
        parse_settings(data)


def test_empty_model_name_rejected() -> None:
    data = {"models": {"m": {"access": "claude_cli", "command": "c", "model": ""}}}
    with pytest.raises(SettingsError):
        parse_settings(data)


@pytest.mark.parametrize("reserved", ["none", "failed", "partial", "partial (1/2)"])
def test_reserved_model_key_rejected(reserved: str) -> None:
    # A key equal to a header sentinel, bare or as a coverage fraction, would
    # hide the stage's outcome.
    data = {
        "models": {reserved: {"access": "claude_cli", "command": "c", "model": "x"}}
    }
    with pytest.raises(SettingsError):
        parse_settings(data)


@pytest.mark.parametrize("engine", ["raw2md-engine", "marker", "pandoc", "djvu"])
def test_reserved_engine_name_rejected_as_model_key(engine: str) -> None:
    # A key equal to an engine name would make --engine ambiguous.
    data = {"models": {engine: {"access": "claude_cli", "command": "c", "model": "x"}}}
    with pytest.raises(SettingsError):
        parse_settings(data)


@pytest.mark.parametrize("engine", ["raw2md-engine", "marker", "pandoc", "djvu"])
def test_reserved_engine_name_rejected_in_operations_allowed(engine: str) -> None:
    data = {
        "models": {"m": {"access": "claude_cli", "command": "c", "model": "x"}},
        "operations": {"post": {"allowed": ["m", engine]}},
    }
    with pytest.raises(SettingsError):
        parse_settings(data)


def test_boolean_limit_rejected() -> None:
    data = {
        "models": {
            "m": {"access": "gemini_api", "key_env": "K", "model": "x", "rpm": True}
        }
    }
    with pytest.raises(SettingsError):
        parse_settings(data)


def test_request_window_fields_are_read() -> None:
    data = {
        "models": {
            "m": {
                "access": "gemini_api",
                "key_env": "K",
                "model": "x",
                "pages_per_request": 4,
                "max_request_bytes": 1024,
            }
        },
        "operations": {"inspection": {"allowed": ["m"]}},
    }
    model = parse_settings(data).models["m"]
    assert model.pages_per_request == 4
    assert model.max_request_bytes == 1024


def test_request_window_fields_are_optional() -> None:
    # Absent fields leave the built-in window in force.
    data = {
        "models": {"m": {"access": "gemini_api", "key_env": "K", "model": "x"}},
        "operations": {"inspection": {"allowed": ["m"]}},
    }
    model = parse_settings(data).models["m"]
    assert model.pages_per_request is None
    assert model.max_request_bytes is None


@pytest.mark.parametrize("field", ["pages_per_request", "max_request_bytes"])
@pytest.mark.parametrize("value", [0, -1])
def test_non_positive_request_window_rejected(field: str, value: int) -> None:
    # A zero window is a typo, not a setting.
    data = {
        "models": {
            "m": {"access": "gemini_api", "key_env": "K", "model": "x", field: value}
        }
    }
    with pytest.raises(SettingsError, match="must be positive"):
        parse_settings(data)


def _api_model_data(**fields: Any) -> dict[str, Any]:
    return {
        "models": {
            "m": {"access": "gemini_api", "key_env": "K", "model": "x", **fields}
        },
        "operations": {"inspection": {"allowed": ["m"]}},
    }


def _cli_post_model_data(**fields: Any) -> dict[str, Any]:
    return {
        "models": {
            "m": {"access": "claude_cli", "command": "c", "model": "x", **fields}
        },
        "operations": {"post": {"allowed": ["m"]}},
    }


@pytest.mark.parametrize("model", ["vendor/model:online", "vendor/model:free:online"])
def test_openrouter_web_search_variant_rejected(model: str) -> None:
    data = _api_model_data(access="openrouter_api", model=model)
    with pytest.raises(SettingsError, match="web search"):
        parse_settings(data)


@pytest.mark.parametrize("model", ["vendor/online-model", "vendor/model:free"])
def test_openrouter_model_without_the_variant_accepted(model: str) -> None:
    data = _api_model_data(access="openrouter_api", model=model)
    assert parse_settings(data).models["m"].model == model


def test_online_variant_check_is_for_openrouter_only() -> None:
    assert parse_settings(_api_model_data(model="x:online")).models["m"].model == (
        "x:online"
    )


@pytest.mark.parametrize("value", [0, 0.2, 2])
def test_temperature_is_read_as_a_float(value: float) -> None:
    # An integer temperature reaches the provider as a float.
    model = parse_settings(_api_model_data(temperature=value)).models["m"]
    assert model.temperature == float(value)


def test_temperature_is_optional() -> None:
    # An absent field sends nothing, so the provider's default holds.
    assert parse_settings(_api_model_data()).models["m"].temperature is None
    assert parse_settings(_api_model_data(temperature=0.2)).models["m"].temperature == (
        0.2
    )


@pytest.mark.parametrize("value", [-0.1, 2.1])
def test_temperature_outside_the_range_rejected(value: float) -> None:
    # Refused at load time, before any file is converted.
    with pytest.raises(SettingsError, match="between"):
        parse_settings(_api_model_data(temperature=value))


@pytest.mark.parametrize("value", ["0.2", True])
def test_non_numeric_temperature_rejected(value: object) -> None:
    # A boolean is an int subclass, so it passes a bare numeric check.
    with pytest.raises(SettingsError, match="must be a number"):
        parse_settings(_api_model_data(temperature=value))


def test_temperature_rejected_for_cli_access() -> None:
    # Print mode takes only a model name, so a temperature would be dropped.
    data = {
        "models": {
            "m": {
                "access": "claude_cli",
                "command": "claude",
                "model": "x",
                "temperature": 0.2,
            }
        },
        "operations": {"post": {"allowed": ["m"]}},
    }
    with pytest.raises(SettingsError, match="key access only"):
        parse_settings(data)


def test_default_settings_ships_the_openrouter_model() -> None:
    model = default_settings().models["openrouter_api"]
    assert model.access == "openrouter_api"
    assert model.key_env == "OPENROUTER_API_KEY"
    assert model.model == "anthropic/claude-haiku-5.5"
    assert model.pages_per_request == 8
    assert model.max_request_bytes == 20971520
    assert model.image_long_side == 2000
    assert (model.rpm, model.tpm, model.rpd) == (None, None, None)
    assert model.temperature is None


def _openrouter_data(**fields: Any) -> dict[str, Any]:
    return {
        "models": {
            "m": {"access": "openrouter_api", "key_env": "K", "model": "x", **fields}
        },
        "operations": {"post": {"allowed": ["m"]}},
    }


def test_openrouter_model_requires_key_env() -> None:
    data = {"models": {"m": {"access": "openrouter_api", "model": "x"}}}
    with pytest.raises(SettingsError, match="key_env"):
        parse_settings(data)


def test_openrouter_temperature_is_optional() -> None:
    assert parse_settings(_openrouter_data()).models["m"].temperature is None
    model = parse_settings(_openrouter_data(temperature=0.5)).models["m"]
    assert model.temperature == 0.5


def test_openrouter_model_refuses_cli_fields() -> None:
    with pytest.raises(SettingsError, match="CLI access only"):
        parse_settings(_openrouter_data(cli_timeout_s=5))


def test_openrouter_model_accepts_the_image_long_side() -> None:
    model = parse_settings(_openrouter_data(image_long_side=1600)).models["m"]
    assert model.image_long_side == 1600


# --- CLI timeout -------------------------------------------------------------


def test_cli_timeout_is_optional() -> None:
    # Absence leaves the provider's own fallback in force.
    assert parse_settings(_cli_post_model_data()).models["m"].cli_timeout_s is None


def test_cli_timeout_is_read() -> None:
    model = parse_settings(_cli_post_model_data(cli_timeout_s=300)).models["m"]
    assert model.cli_timeout_s == 300


@pytest.mark.parametrize("value", [0, -1])
def test_non_positive_cli_timeout_rejected(value: int) -> None:
    # A non-positive timeout is a typo, not a setting.
    with pytest.raises(SettingsError, match="must be positive"):
        parse_settings(_cli_post_model_data(cli_timeout_s=value))


@pytest.mark.parametrize("value", ["300", True, 1.5])
def test_non_integer_cli_timeout_rejected(value: object) -> None:
    # A boolean is an int subclass, so it passes a bare numeric check.
    with pytest.raises(SettingsError, match="must be an integer"):
        parse_settings(_cli_post_model_data(cli_timeout_s=value))


def test_cli_timeout_rejected_for_api_access() -> None:
    # An `api` request has its own transport timeout, so the value is refused.
    with pytest.raises(SettingsError, match="CLI access only"):
        parse_settings(_api_model_data(cli_timeout_s=120))


# --- rpd reset zone ----------------------------------------------------------


def test_rpd_reset_zone_is_optional() -> None:
    # The provider applies its own default zone.
    assert parse_settings(_api_model_data()).models["m"].rpd_reset_zone is None


def test_rpd_reset_zone_is_read() -> None:
    model = parse_settings(
        _api_model_data(rpd_reset_zone="America/Los_Angeles")
    ).models["m"]
    assert model.rpd_reset_zone == "America/Los_Angeles"


def test_unknown_rpd_reset_zone_rejected() -> None:
    # Refused at load time; the type lets `doctor` tell a broken tzdata apart.
    with pytest.raises(UnknownZoneError, match="not a known time zone"):
        parse_settings(_api_model_data(rpd_reset_zone="Mars/Olympus_Mons"))


def test_non_string_rpd_reset_zone_rejected() -> None:
    with pytest.raises(SettingsError, match="must be a non-empty string"):
        parse_settings(_api_model_data(rpd_reset_zone=1))


@pytest.mark.parametrize("value", ["../UTC", "/UTC"])
def test_malformed_rpd_reset_zone_rejected(value: str) -> None:
    # A path-like key raises ValueError in zoneinfo; both land the same.
    with pytest.raises(SettingsError, match="not a known time zone"):
        parse_settings(_api_model_data(rpd_reset_zone=value))


# --- Engine recognition batch size -----------------------------------------


def _cli_model_data(**engine: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "models": {"m": {"access": "claude_cli", "command": "c", "model": "x"}},
        "operations": {},
    }
    if engine:
        data["raw2md-engine"] = engine
    return data


def test_engine_section_absent_leaves_batch_size_unset() -> None:
    assert parse_settings(_cli_model_data()).engine_recognition_batch_size is None


def test_engine_batch_size_default_string_leaves_it_unset() -> None:
    data = _cli_model_data(recognition_batch_size="default")
    assert parse_settings(data).engine_recognition_batch_size is None


def test_engine_batch_size_is_read() -> None:
    data = _cli_model_data(recognition_batch_size=4)
    assert parse_settings(data).engine_recognition_batch_size == 4


def test_engine_section_must_be_object() -> None:
    data = _cli_model_data()
    data["raw2md-engine"] = ["not an object"]
    with pytest.raises(SettingsError, match="'raw2md-engine' must be an object"):
        parse_settings(data)


@pytest.mark.parametrize("section", [{"recognition_batch_size": 8}, {}])
def test_retired_marker_section_names_the_new_one(section: dict[str, Any]) -> None:
    # Ignoring the 0.1.x section would drop the batch size silently.
    data = _cli_model_data()
    data["marker"] = section
    with pytest.raises(SettingsError, match="'marker' section is now 'raw2md-engine'"):
        parse_settings(data)


@pytest.mark.parametrize("value", [0, -1])
def test_engine_batch_size_non_positive_rejected(value: int) -> None:
    # A non-positive batch is a typo, not a setting.
    data = _cli_model_data(recognition_batch_size=value)
    with pytest.raises(SettingsError, match="must be positive"):
        parse_settings(data)


@pytest.mark.parametrize("value", [8.5, "auto", True])
def test_engine_batch_size_invalid_value_rejected(value: object) -> None:
    # Only a positive integer or the literal "default" is read.
    data = _cli_model_data(recognition_batch_size=value)
    with pytest.raises(SettingsError, match="positive integer"):
        parse_settings(data)


def test_engine_max_threads_absent_or_auto_sets_no_ceiling() -> None:
    assert parse_settings(_cli_model_data()).engine_max_threads is None
    data = _cli_model_data(max_threads="auto")
    assert parse_settings(data).engine_max_threads is None


def test_engine_max_threads_is_read() -> None:
    assert parse_settings(_cli_model_data(max_threads=2)).engine_max_threads == 2


@pytest.mark.parametrize("value", [0, -1])
def test_engine_max_threads_non_positive_rejected(value: int) -> None:
    data = _cli_model_data(max_threads=value)
    with pytest.raises(SettingsError, match="max_threads' must be positive"):
        parse_settings(data)


@pytest.mark.parametrize("value", [True, False, 1.5, "default", "2"])
def test_engine_max_threads_invalid_value_rejected(value: object) -> None:
    data = _cli_model_data(max_threads=value)
    with pytest.raises(SettingsError, match="positive integer or 'auto'"):
        parse_settings(data)


def test_unknown_operation_rejected() -> None:
    data = {
        "models": {"m": {"access": "claude_cli", "command": "c", "model": "x"}},
        "operations": {"translate": {"allowed": ["m"]}},
    }
    with pytest.raises(SettingsError):
        parse_settings(data)


def test_allowed_must_be_list_of_strings() -> None:
    data = {
        "models": {"m": {"access": "claude_cli", "command": "c", "model": "x"}},
        "operations": {"post": {"allowed": "m"}},
    }
    with pytest.raises(SettingsError):
        parse_settings(data)


def test_log_file_must_be_bool() -> None:
    data = {
        "models": {"m": {"access": "claude_cli", "command": "c", "model": "x"}},
        "log_file": "yes",
    }
    with pytest.raises(SettingsError):
        parse_settings(data)


def _log_keep_data(value: object) -> dict[str, object]:
    return {
        "models": {"m": {"access": "claude_cli", "command": "c", "model": "x"}},
        "operations": {},
        "log_keep": value,
    }


def test_log_keep_defaults_to_ten() -> None:
    data = _log_keep_data(0)
    del data["log_keep"]
    assert parse_settings(data).log_keep == 10
    assert default_settings().log_keep == 10


@pytest.mark.parametrize("value", [0, 1, 25])
def test_log_keep_accepts_an_integer_from_zero(value: int) -> None:
    assert parse_settings(_log_keep_data(value)).log_keep == value


@pytest.mark.parametrize("value", [-1, True, False, 1.5, "10", [3]])
def test_log_keep_rejects_other_values(value: object) -> None:
    with pytest.raises(SettingsError, match="log_keep"):
        parse_settings(_log_keep_data(value))


def test_default_template_names_log_keep() -> None:
    assert json.loads(default_settings_text())["log_keep"] == 10


# --- Precedence and capability matrix --------------------------------------


@pytest.mark.parametrize(
    ("flag", "configured", "expected"),
    [
        # flag=True is RunConfig.log_file's CLI default (no --no-log-file);
        # flag=False is --no-log-file, which can only turn logging off.
        (True, True, True),
        (True, False, False),
        (False, True, False),
        (False, False, False),
    ],
)
def test_log_file_precedence(flag: bool, configured: bool, expected: bool) -> None:
    settings = Settings(models={}, operations={}, log_file=configured)
    assert resolve_log_file(flag, settings) is expected


def test_missing_log_file_field_defaults_to_on() -> None:
    data = {
        "models": {"m": {"access": "claude_cli", "command": "c", "model": "x"}},
        "operations": {},
    }
    assert parse_settings(data).log_file is True


def _model(access: str) -> ModelConfig:
    return ModelConfig(
        access=access,
        model="x",
        key_env="K" if access in ("gemini_api", "openrouter_api") else None,
        command="c" if access in ("claude_cli", "codex_cli") else None,
        rpm=None,
        tpm=None,
        rpd=None,
    )


@pytest.mark.parametrize("operation", ["ocr", "inspection"])
def test_vision_follows_the_access_type(operation: str) -> None:
    assert model_can_serve(_model("gemini_api"), operation) is True
    assert model_can_serve(_model("codex_cli"), operation) is True
    assert model_can_serve(_model("openrouter_api"), operation) is True
    assert model_can_serve(_model("claude_cli"), operation) is False


def test_any_model_can_serve_post() -> None:
    assert model_can_serve(_model("gemini_api"), "post") is True
    assert model_can_serve(_model("claude_cli"), "post") is True
    assert model_can_serve(_model("codex_cli"), "post") is True


# --- `settings` subcommand -------------------------------------------------


def test_path_prints_location(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run_settings_command(["path"]) == 0
    assert capsys.readouterr().out.strip() == str(settings_file())


def test_show_prints_contents(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = settings_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(default_settings_text(), encoding="utf-8")
    assert run_settings_command(["show"]) == 0
    assert capsys.readouterr().out == default_settings_text()


def test_show_missing_file_hints(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run_settings_command(["show"]) == 0
    assert "raw2md init" in capsys.readouterr().err


def test_unknown_action_is_argument_error(home: Path) -> None:
    with pytest.raises(SystemExit) as exc_info:
        run_settings_command(["nonsense"])
    assert exc_info.value.code == 2


# --- `settings check` --------------------------------------------------------


def test_check_missing_file_is_not_error(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run_settings_command(["check"]) == 0
    assert "does not exist" in capsys.readouterr().err


def test_check_valid_file_is_ok(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = settings_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(default_settings_text(), encoding="utf-8")
    assert run_settings_command(["check"]) == 0
    assert "OK" in capsys.readouterr().out


def test_check_malformed_json_is_argument_error(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = settings_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{ not json", encoding="utf-8")
    assert run_settings_command(["check"]) == 2
    assert "invalid" in capsys.readouterr().err


def test_check_unknown_model_reference_is_argument_error(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The schema parses the two sections apart; check catches the reference.
    data = {
        "models": {"m": {"access": "claude_cli", "command": "c", "model": "x"}},
        "operations": {"post": {"allowed": ["m", "ghost"]}},
    }
    path = settings_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    assert run_settings_command(["check"]) == 2
    err = capsys.readouterr().err
    assert "post" in err
    assert "ghost" in err


def test_check_reserved_engine_name_is_argument_error(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = {
        "models": {"pandoc": {"access": "claude_cli", "command": "c", "model": "x"}}
    }
    path = settings_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    assert run_settings_command(["check"]) == 2
    assert "pandoc" in capsys.readouterr().err


# --- cleaning witness bar --------------------------------------------------


def _cleaning_data(**cleaning: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "models": {"m": {"access": "claude_cli", "command": "c", "model": "x"}},
        "operations": {},
    }
    if cleaning:
        data["cleaning"] = cleaning
    return data


def test_cleaning_section_absent_leaves_the_witness_bar_unset() -> None:
    assert parse_settings(_cleaning_data()).cleaning_witness_min is None


def test_cleaning_witness_bar_is_read() -> None:
    assert parse_settings(_cleaning_data(witness_min=5)).cleaning_witness_min == 5


def test_default_settings_state_the_cleaning_witness_bar() -> None:
    # The template spells the bar out: the one cleaning threshold a document
    # can need tuned.
    assert default_settings().cleaning_witness_min == DEFAULT_WITNESS_MIN


def test_cleaning_section_must_be_object() -> None:
    data = _cleaning_data()
    data["cleaning"] = ["not an object"]
    with pytest.raises(SettingsError, match="'cleaning'"):
        parse_settings(data)


@pytest.mark.parametrize("value", [1, 0, -3])
def test_cleaning_witness_bar_below_the_floor_rejected(value: int) -> None:
    # A bar of one would license a repair on no evidence.
    with pytest.raises(SettingsError, match="at least"):
        parse_settings(_cleaning_data(witness_min=value))


@pytest.mark.parametrize("value", [5.5, "many", True])
def test_cleaning_witness_bar_non_integer_rejected(value: object) -> None:
    with pytest.raises(SettingsError, match="must be an integer"):
        parse_settings(_cleaning_data(witness_min=value))


# --- quality ok score ------------------------------------------------------


def _quality_data(**quality: Any) -> dict[str, Any]:
    data = _cleaning_data()
    data["quality"] = quality
    return data


def test_quality_section_absent_leaves_the_ok_score_unset() -> None:
    assert parse_settings(_cleaning_data()).quality_ok_score is None


def test_quality_section_without_ok_score_leaves_it_unset() -> None:
    assert parse_settings(_quality_data()).quality_ok_score is None


@pytest.mark.parametrize("value", [0, 50, 100])
def test_quality_ok_score_is_read(value: int) -> None:
    assert parse_settings(_quality_data(ok_score=value)).quality_ok_score == value


def test_default_settings_state_the_quality_ok_score() -> None:
    assert default_settings().quality_ok_score == DEFAULT_OK_SCORE


def test_quality_section_must_be_object() -> None:
    data = _cleaning_data()
    data["quality"] = ["not an object"]
    with pytest.raises(SettingsError, match="'quality'"):
        parse_settings(data)


@pytest.mark.parametrize("value", [-1, 101])
def test_quality_ok_score_out_of_range_rejected(value: int) -> None:
    with pytest.raises(SettingsError, match="between 0 and 100"):
        parse_settings(_quality_data(ok_score=value))


@pytest.mark.parametrize("value", [50.5, "high", True])
def test_quality_ok_score_non_integer_rejected(value: object) -> None:
    with pytest.raises(SettingsError, match="must be an integer"):
        parse_settings(_quality_data(ok_score=value))
