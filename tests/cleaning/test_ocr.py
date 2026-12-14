"""Tests for the two families `cleaning.ocr` holds.

The LLM-OCR route extracts only its own figure crops, so any other image link,
a hyperlink, or a bracketed placeholder in its output is invented and stripped.
Recognition damage is repaired only where the body itself attests the right
spelling.
"""

from __future__ import annotations

import logging
from dataclasses import replace
from pathlib import Path

import pytest

from raw2md.cleaner import CleanOptions, clean, clean_in_place
from raw2md.cleaning import DEFAULT_WITNESS_MIN
from raw2md.cleaning.prose import HOMOGLYPH_LATIN_TO_CYRILLIC
from raw2md.header import ConversionMethod
from raw2md.keywords import default_keywords

_TO_CYRILLIC = str.maketrans(HOMOGLYPH_LATIN_TO_CYRILLIC)

# ---- --engine <model>: dropping fabricated links and placeholders -------------

_OCR_OPTIONS = CleanOptions(llm_ocr=True)


def test_ocr_image_link_is_removed() -> None:
    # Without a folder to check against, no link can be a crop.
    text = "before\n\n![](img_p22.png)\n\nafter\n"
    assert clean(text, _OCR_OPTIONS) == "before\n\nafter\n"


def test_ocr_external_image_url_is_removed() -> None:
    text = "before\n\n![image](https://i.imgur.com/gK9Q5fS.jpg)\n\nafter\n"
    assert clean(text, _OCR_OPTIONS) == "before\n\nafter\n"


def test_ocr_html_image_tag_is_removed() -> None:
    text = 'before\n\n<img src="img_0.png" alt="fig">\n\nafter\n'
    assert clean(text, _OCR_OPTIONS) == "before\n\nafter\n"


def test_ocr_external_hyperlink_is_unwrapped() -> None:
    # A scanned page has no hyperlinks; the visible text stays.
    text = "before\n\nSee [source](https://example.com/page).\n\nafter\n"
    assert clean(text, _OCR_OPTIONS) == "before\n\nSee source.\n\nafter\n"


def test_ocr_invented_placeholder_is_removed() -> None:
    text = "before\n\n[Изображение ленточного конвейера]\n\nafter\n"
    assert clean(text, _OCR_OPTIONS) == "before\n\nafter\n"


def test_ocr_placeholder_words_come_from_the_dictionary() -> None:
    options = CleanOptions(
        llm_ocr=True,
        keywords=replace(default_keywords(), image_placeholders=("вставк*",)),
    )
    stated = "\n".join(["before", "", "[Вставка картинки]", "", "after"]) + "\n"
    assert clean(stated, options) == "before\n\nafter\n"
    dropped = "\n".join(["before", "", "[Изображение конвейера]", "", "after"]) + "\n"
    assert clean(dropped, options) == dropped


def test_ocr_uncertainty_marker_survives() -> None:
    text = "before [unreadable] after\n"
    assert clean(text, _OCR_OPTIONS) == text


def test_ocr_unrelated_bracket_line_survives() -> None:
    text = "before\n\n[1]\n\nafter\n"
    assert clean(text, _OCR_OPTIONS) == text


def test_ocr_bracket_line_with_unrelated_ris_substring_survives() -> None:
    # Words that only contain the letters of the figure keyword are no caption.
    text = "before\n\n[Риски и юрисдикция проекта]\n\nafter\n"
    assert clean(text, _OCR_OPTIONS) == text


def test_ocr_lost_page_marker_survives() -> None:
    text = "before\n\n[page 2 not recognized]\n\nafter\n"
    assert clean(text, _OCR_OPTIONS) == text


def test_ocr_placeholder_matching_a_caption_keeps_the_text() -> None:
    # A placeholder repeating a caption of the body loses only its brackets.
    # Joined, so no `\n` escape touches a Cyrillic word (RUF001).
    caption = "Рис. 1. Ленточный конвейер."
    text = "\n".join([caption, "", f"[{caption}]"]) + "\n"
    assert clean(text, _OCR_OPTIONS) == "\n".join([caption, "", caption]) + "\n"


def test_ocr_real_caption_is_untouched() -> None:
    text = "Рис. 1. Ленточный конвейер.\n"
    assert clean(text, _OCR_OPTIONS) == text


def test_ocr_image_inside_html_table_cell_is_removed() -> None:
    text = '<table>\n<tr><td><img src="fake.png"></td><td>data</td></tr>\n</table>\n'
    assert clean(text, _OCR_OPTIONS) == (
        "<table>\n<tr><td></td><td>data</td></tr>\n</table>\n"
    )


def test_ocr_external_link_inside_html_table_cell_is_unwrapped() -> None:
    text = "<table>\n<tr><td>[source](https://example.com)</td></tr>\n</table>\n"
    assert clean(text, _OCR_OPTIONS) == (
        "<table>\n<tr><td>source</td></tr>\n</table>\n"
    )


def test_ocr_reference_style_image_is_removed() -> None:
    text = "before\n\n![fig][1]\n\n[1]: img_p1.png\n\nafter\n"
    assert clean(text, _OCR_OPTIONS) == "before\n\nafter\n"


def test_ocr_reference_style_external_link_is_unwrapped() -> None:
    text = "before\n\nSee [source][1] for more.\n\n[1]: https://example.com/page\n\nafter\n"
    assert clean(text, _OCR_OPTIONS) == "before\n\nSee source for more.\n\nafter\n"


def test_ocr_reference_style_label_matches_case_insensitively() -> None:
    # CommonMark matches reference labels regardless of case and spacing.
    text = "before\n\nSee [source][Ref] for more.\n\n[ref]: https://example.com/page\n\nafter\n"
    assert clean(text, _OCR_OPTIONS) == "before\n\nSee source for more.\n\nafter\n"


def test_ocr_collapsed_reference_image_is_removed() -> None:
    text = "before\n\n![fig][]\n\n[fig]: img_p1.png\n\nafter\n"
    assert clean(text, _OCR_OPTIONS) == "before\n\nafter\n"


def test_ocr_collapsed_reference_external_link_is_unwrapped() -> None:
    text = "before\n\nSee [Source][] for more.\n\n[source]: https://example.com/page\n\nafter\n"
    assert clean(text, _OCR_OPTIONS) == "before\n\nSee Source for more.\n\nafter\n"


def test_ocr_collapsed_reference_keeps_a_definition_still_in_use() -> None:
    text = "![fig][]\n\nSee [fig][] below.\n\n[fig]: #appendix\n"
    assert clean(text, _OCR_OPTIONS) == "See [fig][] below.\n\n[fig]: #appendix\n"


def test_ocr_reference_style_local_link_is_untouched() -> None:
    text = "See [section][1] below.\n\n[1]: #appendix\n"
    assert clean(text, _OCR_OPTIONS) == text


def test_ocr_reference_style_removal_is_idempotent() -> None:
    text = (
        "before\n\n![fig][1]\n\n[1]: img_p1.png\n\n"
        "See [source][2] too.\n\n[2]: https://example.com/page\n\nafter\n"
    )
    once = clean(text, _OCR_OPTIONS)
    assert clean(once, _OCR_OPTIONS) == once


def test_ocr_link_to_an_extracted_crop_survives(tmp_path: Path) -> None:
    media = tmp_path / "a"
    media.mkdir()
    (media / "_page_0_Figure_0.png").write_bytes(b"png")
    options = replace(_OCR_OPTIONS, base_dir=tmp_path)
    text = "before\n\n![](a/_page_0_Figure_0.png)\n\nafter\n"
    assert clean(text, options) == text


def test_ocr_link_to_a_missing_file_is_removed_under_a_base_dir(
    tmp_path: Path,
) -> None:
    options = replace(_OCR_OPTIONS, base_dir=tmp_path)
    text = "before\n\n![](a/_page_0_Figure_0.png)\n\nafter\n"
    assert clean(text, options) == "before\n\nafter\n"


def test_ocr_link_to_a_folder_is_removed(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    options = replace(_OCR_OPTIONS, base_dir=tmp_path)
    text = "before\n\n![](a)\n\nafter\n"
    assert clean(text, options) == "before\n\nafter\n"


def test_engine_route_image_links_are_not_touched() -> None:
    # The strip is gated on `llm_ocr`, not on the method.
    options = CleanOptions(method=ConversionMethod.BUNDLED)
    text = "before\n\n![](img_p22.png)\n\nafter\n"
    assert clean(text, options) == text


def test_ocr_fabrication_removal_is_idempotent() -> None:
    text = (
        "before\n\n![](img_p22.png)\n\n"
        "[Изображение ленточного конвейера]\n\n"
        "See [source](https://example.com/page).\n\nafter\n"
    )
    once = clean(text, _OCR_OPTIONS)
    assert clean(once, _OCR_OPTIONS) == once


# ---- the token the body attests ----------------------------------------------

# Every body prints its own witness, so a low bar keeps the bodies short.
_ATTESTED = CleanOptions(witness_min=5, method=ConversionMethod.BUNDLED)


def _body(*paragraphs: str) -> str:
    """A body from `paragraphs`, one blank line apart."""
    return "\n\n".join(paragraphs) + "\n"


def _repeated(token: str, times: int) -> str:
    """`token` spelled `times` times over, the witness a body states."""
    return " ".join([token] * times)


def test_code_case_comes_from_the_capitalised_witness() -> None:
    text = _body(
        "Catalogue: " + _repeated("KX4702300", 5) + ".",
        "Item kx4702300 is listed in the inventory.",
    )
    fixed = clean_in_place(text, _ATTESTED)
    assert "kx4702300" not in fixed
    assert fixed.count("KX4702300") == 6


def test_code_case_without_a_witness_is_left_alone() -> None:
    text = _body("Item kx4702300 is listed in the inventory.")
    assert clean_in_place(text, _ATTESTED) == text


def test_code_the_body_mostly_prints_in_lower_case_is_left_alone() -> None:
    text = _body(
        "Inventory: " + _repeated("kx4702300", 6) + ".",
        "Catalogue: " + _repeated("KX4702300", 5) + ".",
    )
    assert clean_in_place(text, _ATTESTED) == text


def test_a_word_is_not_read_as_a_code() -> None:
    text = _body(
        "Heading: " + _repeated("TABLE", 5) + ".",
        "Here the table is given in full.",
    )
    assert clean_in_place(text, _ATTESTED) == text


def test_a_single_letter_label_is_not_read_as_a_code() -> None:
    text = _body(
        "Diagram: " + _repeated("X1", 5) + ".",
        "Point x1 is marked on the diagram.",
    )
    assert clean_in_place(text, _ATTESTED) == text


def test_a_word_is_repaired_into_the_spelling_the_body_attests() -> None:
    text = _body(
        "Values of " + _repeated("velocity", 5) + " are listed below.",
        "Here veloclty is misspelled.",
    )
    fixed = clean_in_place(text, _ATTESTED)
    assert "veloclty" not in fixed
    assert fixed.count("velocity") == 6


def test_a_word_below_the_witness_bar_is_left_alone() -> None:
    text = _body(
        "Values of " + _repeated("velocity", 4) + " are listed below.",
        "Here veloclty is misspelled.",
    )
    assert clean_in_place(text, _ATTESTED) == text


def test_a_word_with_two_attested_neighbours_is_left_alone() -> None:
    # An inflection has two frequent neighbours, so no repair is decidable.
    text = _body(
        "Values of " + _repeated("worker", 5) + " are listed below.",
        "Here " + _repeated("worked", 5) + " is measured.",
        "The form workes is given apart.",
    )
    assert clean_in_place(text, _ATTESTED) == text


def test_a_short_word_is_never_repaired() -> None:
    text = _body(
        "Here " + _repeated("load", 5) + " is described.",
        "Then lead is mentioned apart.",
    )
    assert clean_in_place(text, _ATTESTED) == text


def test_a_repaired_word_carries_the_case_of_its_own_occurrence() -> None:
    text = _body(
        "Values of " + _repeated("velocity", 5) + " are listed below.",
        "Veloclty is misspelled.",
    )
    assert "Velocity is misspelled" in clean_in_place(text, _ATTESTED)


def test_a_fenced_block_neither_votes_nor_is_repaired() -> None:
    text = "\n".join(
        [
            "Catalogue: " + _repeated("KX4702300", 5) + ".",
            "",
            "```",
            "kx4702300",
            "```",
            "",
        ]
    )
    assert clean_in_place(text, _ATTESTED) == text


def test_the_witness_bar_comes_from_the_options() -> None:
    text = _body(
        "Values of " + _repeated("velocity", 5) + " are listed below.",
        "Here veloclty is misspelled.",
    )
    assert "veloclty" not in clean_in_place(text, _ATTESTED)
    assert clean_in_place(text, replace(_ATTESTED, witness_min=6)) == text


def test_the_default_bar_is_the_rules_own() -> None:
    text = _body(
        "Values of " + _repeated("velocity", 5) + " are listed below.",
        "Here veloclty is misspelled.",
    )
    options = CleanOptions(method=ConversionMethod.BUNDLED)
    assert options.witness_min == DEFAULT_WITNESS_MIN
    assert clean_in_place(text, options) == text


def test_look_alike_word_becomes_its_attested_cyrillic_twin() -> None:
    # A small Cyrillic `te` prints like a Latin capital, so the twin keeps
    # only the case of the first letter.
    text = _body(
        "Ответ: " + _repeated("нет", 5) + ".",
        "| Режим | HeT |",
    )
    fixed = clean_in_place(text, _ATTESTED)
    assert "| Режим | Нет |" in fixed.split("\n")


def test_look_alike_word_with_a_small_head_gets_a_small_twin() -> None:
    text = _body(
        "Время: " + _repeated("сек", 5) + ".",
        "Интервал 5 ceK между замерами.",
    )
    assert "Интервал 5 сек между замерами." in clean_in_place(text, _ATTESTED)


def test_look_alike_word_below_the_witness_bar_is_left_alone() -> None:
    text = _body(
        "Ответ: " + _repeated("нет", 4) + ".",
        "| Режим | HeT |",
    )
    assert clean_in_place(text, _ATTESTED) == text


def test_look_alike_word_the_body_writes_in_latin_as_often_is_left_alone() -> None:
    text = _body(
        "Ответ: " + _repeated("нет", 5) + ".",
        "Сеть " + _repeated("HeT", 5) + ".",
    )
    assert clean_in_place(text, _ATTESTED) == text


def test_latin_word_across_a_cell_border_is_no_phrase() -> None:
    text = _body(
        "Ответ: " + _repeated("нет", 5) + ".",
        "| Режим | HeT | DP |",
    )
    fixed = clean_in_place(text, _ATTESTED)
    assert "| Режим | Нет | DP |" in fixed.split("\n")


def test_look_alike_word_beside_a_latin_word_is_left_alone() -> None:
    text = _body(
        "Ответ: " + _repeated("не", 5) + ".",
        "Цитата: He said so.",
    )
    assert clean_in_place(text, _ATTESTED) == text


def test_look_alike_word_before_a_comma_and_a_latin_word_is_left_alone() -> None:
    text = _body(
        "Ответ: " + _repeated("не", 5) + ".",
        "Цитата: He, however, said so.",
    )
    assert clean_in_place(text) == text


def test_single_latin_letter_beside_a_look_alike_word_is_a_label() -> None:
    text = _body(
        "Ответ: " + _repeated("то", 5) + ".",
        "Через точку D To проходит прямая.",
    )
    fixed = clean_in_place(text, _ATTESTED)
    assert "Через точку D То проходит прямая." in fixed  # noqa: RUF001


def test_look_alike_word_in_a_hyphen_compound_is_left_alone() -> None:
    text = _body(
        "Ответ: " + _repeated("на", 5) + ".",
        "Блок Ha-процессор подключен.",
    )
    assert clean_in_place(text, _ATTESTED) == text


@pytest.mark.parametrize("token", ["HET", "co", "Oa"])
def test_capital_run_or_ambiguous_twin_is_left_alone(token: str) -> None:
    # A capital run is as often a Latin abbreviation as a Cyrillic one. A twin
    # of look-alike small letters may itself be the same error.
    text = _body(
        "Ответ: " + _repeated(token.translate(_TO_CYRILLIC).lower(), 5) + ".",
        f"Код {token} указан.",
    )
    assert clean_in_place(text, _ATTESTED) == text


_ENGINE_ROUTES = {ConversionMethod.BUNDLED, ConversionMethod.DJVU_BUNDLED}


@pytest.mark.parametrize("method", [*ConversionMethod, None])
def test_attested_repair_runs_on_the_engine_routes_only(
    method: ConversionMethod | None, caplog: pytest.LogCaptureFixture
) -> None:
    text = _body(
        "Catalogue: " + _repeated("KX4702300", 5) + ".",
        "Item kx4702300 is listed in the inventory.",
        "Values of " + _repeated("velocity", 5) + " are listed below.",
        "Here veloclty is misspelled.",
        "Ответ: " + _repeated("нет", 5) + ".",
        "| Режим | HeT |",
    )
    with caplog.at_level(logging.INFO, logger="raw2md"):
        fixed = clean_in_place(text, replace(_ATTESTED, method=method))
    logged = "tokens repaired by the body's own witness" in caplog.text
    if method in _ENGINE_ROUTES:
        assert "veloclty" not in fixed
        assert "kx4702300" not in fixed
        assert "HeT" not in fixed
        assert logged
    else:
        assert fixed == text
        assert not logged


def test_attested_repair_is_idempotent() -> None:
    text = _body(
        "Catalogue: " + _repeated("KX4702300", 5) + ".",
        "Item kx4702300 is listed in the inventory.",
        "Values of " + _repeated("velocity", 5) + " are listed below.",
        "Here veloclty is misspelled.",
        "Ответ: " + _repeated("нет", 5) + ".",
        "| Режим | HeT |",
    )
    once = clean_in_place(text, _ATTESTED)
    assert clean_in_place(once, _ATTESTED) == once
