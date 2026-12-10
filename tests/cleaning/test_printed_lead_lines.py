"""Tests for a bold lead line that a layout box merged into its paragraph."""

from __future__ import annotations

from raw2md.cleaner import CleanOptions, clean_in_place
from raw2md.cleaning import split_printed_lead_lines
from raw2md.mdtext.zones import segments
from raw2md.source_text import SourceText

# A title block as a text layer prints it: one field on each line.
_PAGE = SourceText(
    [
        "\n".join(
            [
                "Clara M. Venn",
                "Institute of Fluid Studies, Northvale University,",
                "Harbour Road 12, Eastport",
                "( 65 ) Prior Publication Data",
                "XY 2031/0012345 A1 Mar. 4 , 2031",
                "BOARD OF THE GUILD",
                "Chair, ODA RENN",
                "Notes on the Model",
                "This note gives the model and its limits.",
            ]
        )
    ]
)


def _split(text: str, source: SourceText = _PAGE) -> str:
    seg_list = split_printed_lead_lines(segments(text), source)
    return "".join(f"{line}\n" for line, _ in seg_list)


def test_a_name_goes_apart_from_its_affiliation() -> None:
    text = (
        "**Clara M. Venn** Institute of Fluid Studies, Northvale University, "
        "Harbour Road 12, Eastport\n"
    )
    assert _split(text) == (
        "**Clara M. Venn**\n\n"
        "Institute of Fluid Studies, Northvale University, Harbour Road 12, "
        "Eastport\n"
    )


def test_a_field_code_stays_with_its_label() -> None:
    text = "(65)**Prior Publication Data** XY 2031/0012345 A1 Mar. 4, 2031\n"
    assert _split(text) == (
        "(65)**Prior Publication Data**\n\nXY 2031/0012345 A1 Mar. 4, 2031\n"
    )


def test_the_whole_clean_keeps_the_split() -> None:
    text = "**BOARD OF THE GUILD** Chair, ODA RENN\n"
    cleaned = clean_in_place(text, CleanOptions(source_text=_PAGE))
    assert cleaned == "**BOARD OF THE GUILD**\n\nChair, ODA RENN\n"


def test_without_a_text_layer_nothing_moves() -> None:
    text = "**BOARD OF THE GUILD** Chair, ODA RENN\n"
    assert _split(text, SourceText.empty()) == text


def test_a_lead_the_source_runs_on_stays() -> None:
    # The page prints the bold words at the head of a line of prose.
    source = SourceText(
        ["Notes on the Model. This note gives the model\nand its limits."]
    )
    text = "**Notes on the Model.** This note gives the model and its limits.\n"
    assert _split(text, source) == text


def test_a_lead_whose_next_line_is_other_text_stays() -> None:
    text = "**Notes on the Model** The limits come first.\n"
    assert _split(text) == text


def test_a_number_or_one_word_in_bold_stays() -> None:
    source = SourceText(["4.10.\nA rod rests on a plane.\nNote\nThe rod is light."])
    text = "**4.10.** A rod rests on a plane.\n\n**Note** The rod is light.\n"
    assert _split(text, source) == text


def test_a_lead_inside_a_paragraph_stays() -> None:
    text = "The guild names its board.\n**BOARD OF THE GUILD** Chair, ODA RENN\n"
    assert _split(text) == text


def test_a_list_item_and_a_heading_stay() -> None:
    text = (
        "- **BOARD OF THE GUILD** Chair, ODA RENN\n\n"
        "## **BOARD OF THE GUILD** Chair, ODA RENN\n"
    )
    assert _split(text) == text


def test_a_lead_after_a_page_mark_splits_as_without_it() -> None:
    plain = "**BOARD OF THE GUILD** Chair, ODA RENN\n"
    marked = "<!-- raw2md:page 2 -->\n" + plain
    assert _split(marked) == "<!-- raw2md:page 2 -->\n" + _split(plain)


def test_successive_leads_split_in_one_pass() -> None:
    source = SourceText(["Notes on the Model\nBOARD OF THE GUILD\nChair, ODA RENN"])
    text = "**Notes on the Model** **BOARD OF THE GUILD** Chair, ODA RENN\n"
    once = _split(text, source)
    assert once == (
        "**Notes on the Model**\n\n**BOARD OF THE GUILD**\n\nChair, ODA RENN\n"
    )
    assert _split(once, source) == once
