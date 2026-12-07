"""Tests for the list rules.

Every repair is conservative: a block that could be real nesting stays as it
stands.
"""

from __future__ import annotations

from raw2md.cleaner import clean, clean_in_place
from raw2md.cleaning.lists import rejoin_split_list_items
from raw2md.mdtext.zones import segments

# ---- list de-nesting ---------------------------------------------------------


def test_numbered_zigzag_restored_to_flat_ordered() -> None:
    # The engine writes a numbered list as alternating `- N.` bullets.
    text = "- 2. A\n  - 3. B\n- 4. C\n"
    assert clean_in_place(text) == "2. A\n3. B\n4. C\n"


def test_paren_delimiter_is_preserved_on_restore() -> None:
    assert clean_in_place("- 2) A\n  - 3) B\n") == "2) A\n3) B\n"


def test_number_bullet_text_after_number_is_kept() -> None:
    assert clean_in_place("- 2. First point\n- 3. Second point\n") == (
        "2. First point\n3. Second point\n"
    )


def test_indented_code_lines_are_not_rewritten_as_lists() -> None:
    # Four-space indented lines are an indented code block.
    text = "para\n\n    - 2. A\n    - 3. B\n"
    assert clean_in_place(text) == text


def test_numeric_bullet_with_restarted_sublist_is_preserved() -> None:
    text = "- 2024. Plan\n  - 1. Scope\n  - 2. Risks\n"
    assert clean_in_place(text) == text


def test_non_ascending_number_bullets_are_left_alone() -> None:
    text = "- 3. C\n  - 1. A\n- 2. B\n"
    assert clean_in_place(text) == text


def test_gapped_numeric_bullets_like_years_are_left_alone() -> None:
    # An ordered list would renumber the years.
    text = "- 2023. Revenue\n- 2025. Profit\n"
    assert clean_in_place(text) == text


def test_lone_numbered_subpoint_child_is_preserved() -> None:
    text = "- A\n- B\n  - 1. Only subpoint\n- C\n"
    assert clean_in_place(text) == text


def test_lone_number_bullet_is_left_alone() -> None:
    text = "- 5. Only numbered\n- other item\n"
    assert clean_in_place(text) == text


def test_number_text_without_boundary_is_not_a_marker() -> None:
    text = "- 2.text\n- 3.more\n"
    assert clean_in_place(text) == text


def test_real_bullet_nesting_is_preserved() -> None:
    text = "- A\n  - B\n  - C\n- D\n"
    assert clean_in_place(text) == text


def test_real_numbered_sub_list_under_parent_is_preserved() -> None:
    text = "- Topic\n  - 1. Intro\n  - 2. Scope\n"
    assert clean_in_place(text) == text


def test_nested_numbered_sublist_restored_independently_of_outer() -> None:
    # The child restart is no break in the parent count; indent widens from 2 to 3.
    text = "- 1. A\n- 2. B\n- 3. Step:\n  - 1. Sub A\n  - 2. Sub B\n- 4. C\n"
    assert clean_in_place(text) == (
        "1. A\n2. B\n3. Step:\n   1. Sub A\n   2. Sub B\n4. C\n"
    )


def test_nested_run_that_does_not_itself_qualify_stays_nested() -> None:
    # The deeper run does not qualify, but shifts with the widened parent marker.
    text = "- 1. A\n- 2. B\n  - detail one\n  - detail two\n- 3. C\n"
    assert clean_in_place(text) == (
        "1. A\n2. B\n   - detail one\n   - detail two\n3. C\n"
    )


def test_parenthesised_numbers_are_lifted_to_one_level() -> None:
    text = "- (1) A\n  - (2) B\n  - (3) C\n"
    assert clean_in_place(text) == "- (1) A\n- (2) B\n- (3) C\n"


def test_letter_series_is_lifted_to_one_level() -> None:
    text = "- a) A\n  - b) B\n- c) C\n"
    assert clean_in_place(text) == "- a) A\n- b) B\n- c) C\n"


def test_ordered_numbers_with_deeper_neighbour_are_lifted() -> None:
    text = "21. A\n   22. B\n23. C\n"
    assert clean_in_place(text) == "21. A\n22. B\n23. C\n"


def test_cyrillic_letter_series_is_lifted_to_one_level() -> None:
    letters = [chr(c) for c in (0x0430, 0x0431, 0x0432)]
    text = "".join(
        f"{'  ' if k == 1 else ''}- {ch}) item\n" for k, ch in enumerate(letters)
    )
    expected = "".join(f"- {ch}) item\n" for ch in letters)
    assert clean_in_place(text) == expected


def test_cyrillic_alphabet_has_no_short_i_between_i_and_ka() -> None:
    # The letter after `и` in a numbering scheme is `к`, so `к` follows `и`.
    text = f"- {chr(0x0438)}) A\n  - {chr(0x043A)}) B\n"
    assert clean_in_place(text) == f"- {chr(0x0438)}) A\n- {chr(0x043A)}) B\n"


def test_bullet_carrying_paren_number_is_lifted_with_descendants() -> None:
    text = "- (1) A\n  - (2) B\n    - n1\n    - n2\n- (3) C\n"
    assert clean_in_place(text) == "- (1) A\n- (2) B\n  - n1\n  - n2\n- (3) C\n"


def test_different_scheme_child_stays_nested() -> None:
    text = "- (1) A\n  - (a) B\n  - (b) C\n"
    assert clean_in_place(text) == text


def test_roman_numerals_are_not_touched() -> None:
    text = "- i) A\n  - ii) B\n"
    assert clean_in_place(text) == text


def test_gapped_paren_numbers_stay_nested() -> None:
    text = "- (1) A\n  - (3) B\n"
    assert clean_in_place(text) == text


def test_nested_numbered_sublist_restore_is_idempotent() -> None:
    text = "- 1. A\n- 2. B\n- 3. Step:\n  - 1. Sub A\n  - 2. Sub B\n- 4. C\n"
    once = clean(text)
    assert clean(once) == once


def test_zigzag_continuation_item_keeps_its_own_child_and_is_restored() -> None:
    # "2. B" has its own child, which shifts from 4 to 3 with it.
    text = "- 1. A\n  - 2. B\n    - note\n- 3. C\n"
    assert clean_in_place(text) == "1. A\n2. B\n   - note\n3. C\n"


def test_numbered_sublist_under_zigzag_continuation_is_restored() -> None:
    # The grandchildren restart their own count, apart from the outer one.
    text = "- 1. A\n  - 2. B\n    - 1. sub\n    - 2. sub\n- 3. C\n"
    assert clean_in_place(text) == "1. A\n2. B\n   1. sub\n   2. sub\n3. C\n"


def test_four_space_nested_numbered_sublist_is_restored() -> None:
    # Inside a confirmed list, a four-space run is not indented code.
    text = "- 1. A\n- 2. B\n- 3. Step:\n    - 1. Sub A\n    - 2. Sub B\n- 4. C\n"
    assert clean_in_place(text) == (
        "1. A\n2. B\n3. Step:\n     1. Sub A\n     2. Sub B\n4. C\n"
    )


def test_real_bullet_nesting_inside_restored_numbered_list_is_preserved() -> None:
    # All three shift by +1, so C stays one level under B.
    text = "- 1. Parent\n  - A\n  - B\n    - C\n  - D\n- 2. Other\n"
    assert clean_in_place(text) == (
        "1. Parent\n   - A\n   - B\n     - C\n   - D\n2. Other\n"
    )


def test_flat_demoted_numbered_list_without_zigzag_is_restored() -> None:
    text = "- 2. A\n- 3. B\n- 4. C\n"
    assert clean_in_place(text) == "2. A\n3. B\n4. C\n"


def test_restored_numbered_list_keeps_a_real_nested_child() -> None:
    # The child shifts from 2 to 3 with the wider `1. ` marker.
    text = "- 1. Topic\n  - detail\n- 2. Other\n"
    assert clean_in_place(text) == "1. Topic\n   - detail\n2. Other\n"


def test_lone_child_among_flush_is_flattened() -> None:
    text = "- A\n- B\n  - C\n- D\n"
    assert clean_in_place(text) == "- A\n- B\n- C\n- D\n"


def test_single_child_after_one_flush_is_left_alone() -> None:
    text = "- A\n  - B\n- C\n"
    assert clean_in_place(text) == text


def test_ordered_markers_are_left_untouched() -> None:
    text = "1. A\n2. B\n3. C\n"
    assert clean_in_place(text) == text


def test_denesting_does_not_cross_a_blank_line() -> None:
    text = "- 2. A\n\n  - 3. B\n"
    assert clean_in_place(text) == text


def test_denesting_does_not_reach_into_a_code_fence() -> None:
    text = "```\n- 2. A\n  - 3. B\n```\n"
    assert clean_in_place(text) == text


def test_spaced_dashes_are_a_thematic_break_not_a_list() -> None:
    text = "para\n\n- - -\n\nmore\n"
    assert clean_in_place(text) == text


def test_list_restore_is_idempotent() -> None:
    text = "- 2. A\n  - 3. B\n- 4. C\n"
    once = clean(text)
    assert clean(once) == once


def test_list_flatten_is_idempotent() -> None:
    text = "- A\n- B\n  - C\n- D\n"
    once = clean(text)
    assert clean(once) == once


def test_restored_numbered_list_with_child_is_idempotent() -> None:
    text = "- 2. A\n- 3. B\n  - detail\n- 4. C\n"
    once = clean(text)
    assert clean(once) == once


def test_bold_numbered_marker_glued_to_text_gets_a_space() -> None:
    # The engine writes the item number as bold text without the space after it.
    assert clean_in_place("- **10.**ZENTRIX\n") == "- **10.** ZENTRIX\n"


def test_bold_numbered_marker_mid_sentence_is_left_alone() -> None:
    text = "- See section **10.**for details\n"
    assert clean_in_place(text) == text


def test_bold_numbered_marker_already_spaced_is_unchanged() -> None:
    text = "- **10.** ZENTRIX\n"
    assert clean_in_place(text) == text


def test_bold_numbered_marker_glued_to_punctuation_is_left_alone() -> None:
    text = "- **10.**, next\n"
    assert clean_in_place(text) == text


def test_bold_marker_space_fix_is_idempotent() -> None:
    text = "- **10.**ZENTRIX\n"
    once = clean(text)
    assert clean(once) == once


def test_bold_numbered_marker_in_indented_code_is_left_alone() -> None:
    text = "para\n\n    - **10.**ZENTRIX\n"
    assert clean_in_place(text) == text


def test_bold_numbered_marker_in_a_nested_list_item_gets_a_space() -> None:
    text = "- Parent\n    - **10.**ZENTRIX\n"
    assert clean_in_place(text) == "- Parent\n    - **10.** ZENTRIX\n"


# ---- stray bullet glyph -------------------------------------------------------


def test_bullet_glyph_trailing_a_list_item_is_dropped() -> None:
    # The engine can put its bullet dingbat at the end of the item above.
    text = "- First item text ❚\n- Second item text\n"
    assert clean_in_place(text) == "- First item text\n- Second item text\n"


def test_bullet_glyph_alone_on_a_line_is_dropped() -> None:
    text = "- First item\n\n❚\n\n- Second item\n"
    assert clean_in_place(text) == "- First item\n\n- Second item\n"


def test_bullet_glyph_opening_a_heading_is_left_alone() -> None:
    text = "### ❚ Mounting Notes\n"
    assert clean_in_place(text) == text


def test_bullet_glyph_inside_a_table_cell_is_left_alone() -> None:
    text = "| A | ❚ one<br>❚ two |\n| --- | --- |\n| B | ❚ three |\n"
    assert clean_in_place(text) == (
        "| A | ❚ one<br>❚ two |\n|---|----------------|\n| B | ❚ three        |\n"
    )


def test_bullet_glyph_trailing_ordinary_prose_is_left_alone() -> None:
    text = "Ordinary prose line ❚\n"
    assert clean_in_place(text) == text


def test_bullet_glyph_drop_is_idempotent() -> None:
    text = "- First item text ❚\n- Second item text\n"
    once = clean(text)
    assert clean(once) == once


def test_bullet_glyph_in_indented_code_is_left_alone() -> None:
    text = "para\n\n    - literal ❚\n    ❚\n"
    assert clean_in_place(text) == text


# ---- literal bullet glyph opening a line ------------------------------------


def test_a_line_opened_with_a_literal_bullet_glyph_becomes_a_marker() -> None:
    text = "Lead-in line here.\n\n• KT 754\n• KT 755\n"
    assert clean_in_place(text) == "Lead-in line here.\n\n- KT 754\n- KT 755\n"


def test_an_indented_literal_bullet_glyph_is_promoted() -> None:
    text = "Lead-in line here.\n\n  • nested note text\n"
    assert clean_in_place(text) == "Lead-in line here.\n\n  - nested note text\n"


def test_a_bullet_glyph_mid_line_is_left_alone() -> None:
    text = "The list separator • is printed between the two field names.\n"
    assert clean_in_place(text) == text


def test_a_bullet_glyph_alone_on_a_line_is_left_alone() -> None:
    text = "First paragraph.\n\n•\n\nSecond paragraph.\n"
    assert clean_in_place(text) == "First paragraph.\n\n•\n\nSecond paragraph.\n"


def test_a_literal_bullet_glyph_in_a_code_fence_is_left_alone() -> None:
    text = "```\n• not a list here\n```\n"
    assert clean_in_place(text) == text


def test_a_bullet_glyph_opening_an_unbordered_table_row_is_left_alone() -> None:
    # A GFM table may omit border pipes, so its first cell opens the line.
    text = "• item | value\n--- | ---\n• other | 12\n"
    assert clean_in_place(text) == "• item  | value\n--------|------\n• other | 12\n"


def test_literal_bullet_promotion_is_idempotent() -> None:
    once = clean_in_place("Lead-in.\n\n• one item\n• two item\n")
    assert clean_in_place(once) == once


# ---- numbered bullets split by blank lines ------------------------------------


def test_loose_numbered_bullet_series_becomes_an_ordered_list() -> None:
    text = "Lead-in.\n\n- 1. First point\n\n- 2. Second point\n\n- 3. Third point\n"
    assert clean_in_place(text) == (
        "Lead-in.\n\n1. First point\n\n2. Second point\n\n3. Third point\n"
    )


def test_loose_series_keeps_the_paren_delimiter() -> None:
    text = "Lead-in.\n\n- 1) First point\n\n- 2) Second point\n"
    assert clean_in_place(text) == "Lead-in.\n\n1) First point\n\n2) Second point\n"


def test_loose_series_with_a_numbering_gap_is_left_alone() -> None:
    text = "Lead-in.\n\n- 1. First point\n\n- 3. Third point\n"
    assert clean_in_place(text) == text


def test_a_single_loose_numbered_bullet_is_left_alone() -> None:
    text = "Lead-in.\n\n- 2. Lone point\n\nAfter.\n"
    assert clean_in_place(text) == text


def test_loose_series_broken_by_a_paragraph_is_left_alone() -> None:
    text = "Lead-in.\n\n- 1. First point\n\nA paragraph.\n\n- 2. Second point\n"
    assert clean_in_place(text) == text


def test_loose_series_restore_is_idempotent() -> None:
    once = clean_in_place("Lead-in.\n\n- 1. One point\n\n- 2. Two point\n")
    assert clean_in_place(once) == once


def test_loose_series_shifts_the_children_of_a_restored_item() -> None:
    text = (
        "Lead-in.\n\n- 1. First point\n\n- 2. Second point\n  - child a\n  - child b\n"
    )
    assert clean_in_place(text) == (
        "Lead-in.\n\n1. First point\n\n2. Second point\n   - child a\n   - child b\n"
    )


def test_loose_series_shifts_the_continuation_of_a_restored_item() -> None:
    text = "Lead-in.\n\n- 1. First point\n\n- 2. Second point\n\n  More of two.\n"
    assert clean_in_place(text) == (
        "Lead-in.\n\n1. First point\n\n2. Second point\n\n   More of two.\n"
    )


def test_roman_sublist_under_a_letter_item_is_kept() -> None:
    text = "- g) A\n- h) B\n  - i) one\n  - ii) two\n"
    assert clean_in_place(text) == text


def test_lift_is_declined_when_indented_text_continues_the_item() -> None:
    text = "21. A\n   22. B\n\n        Continued text.\n"
    assert clean_in_place(text) == text


# ---- list item split from a sentence ----------------------------------------


def test_an_item_carrying_on_a_paragraph_line_joins_it() -> None:
    text = (
        "The wheel turns at a constant speed when the\n\n"
        "- belt runs on the outer rim.\n"
    )
    assert clean_in_place(text) == (
        "The wheel turns at a constant speed when the belt runs on the outer rim.\n"
    )


def test_an_item_carrying_on_the_item_above_joins_it() -> None:
    text = (
        "- **4.2.** A cart moves along a straight track and its speed\n"
        "- grows at a constant rate.\n"
        "  - *Answer.* Ten metres.\n"
    )
    assert clean_in_place(text) == (
        "- **4.2.** A cart moves along a straight track and its speed grows at"
        " a constant rate.\n"
        "  - *Answer.* Ten metres.\n"
    )


def test_an_item_carrying_on_an_ordered_item_joins_it() -> None:
    text = (
        "1. Can three forces that do not lie in one\n"
        "- plane be in balance?\n"
        "2. Name the rules for a pair of forces.\n"
    )
    assert clean_in_place(text) == (
        "1. Can three forces that do not lie in one plane be in balance?\n"
        "2. Name the rules for a pair of forces.\n"
    )


def test_a_hyphen_break_leaves_the_word_to_the_hyphen_rejoin() -> None:
    lead = "The cart keeps its acceleration. The acceleration stays fixed.\n\n"
    text = (
        lead
        + "- A cart moves on a straight track with an accel-\n\n- eration of two.\n"
    )
    joined = rejoin_split_list_items(segments(text), ())
    assert "\n".join(line for line, _ in joined) == (
        lead + "- A cart moves on a straight track with an accel-\neration of two."
    )
    assert clean_in_place(text) == (
        lead + "- A cart moves on a straight track with an acceleration of two.\n"
    )


def test_an_item_breaking_a_word_carries_on_into_the_next_item() -> None:
    text = (
        "- A cart moves on a straight track with an accel-\n"
        "- eration of two, and its veloc-\n"
        "- ity grows.\n"
    )
    joined = rejoin_split_list_items(segments(text), ())
    assert [line for line, _ in joined] == [
        "- A cart moves on a straight track with an accel-",
        "eration of two, and its veloc-",
        "ity grows.",
    ]


def test_a_list_of_lowercase_entries_is_left_alone() -> None:
    text = "The kit holds the parts listed\n- a motor,\n- a belt,\n- a pulley\n"
    assert clean_in_place(text) == text


def test_an_item_under_a_lowercase_entry_is_left_alone() -> None:
    text = "Fruit of the season:\n\n- apples and pears from the north,\n- plums\n"
    assert clean_in_place(text) == text


def test_an_item_under_a_short_line_is_left_alone() -> None:
    # An index head, whose subentry opens in lowercase.
    text = "Vector\n\n- tangent to a curve\n"
    assert clean_in_place(text) == text


def test_an_item_under_a_line_ending_on_a_number_is_left_alone() -> None:
    text = "Speed of a point in a moving frame 12\n- relative to the frame\n"
    assert clean_in_place(text) == text


def test_an_item_under_a_caption_is_left_alone() -> None:
    text = "Fig. 3 Model of the frame\n\n- shows the mesh near the support.\n"
    assert clean_in_place(text) == text


def test_an_item_under_a_heading_is_left_alone() -> None:
    text = "## Motion of the wheel\n\n- shown in the figure below.\n"
    assert clean_in_place(text) == text


def test_an_item_opening_with_a_letter_label_is_left_alone() -> None:
    text = "The load acts on the beam so that the\n- a) shear is zero;\n"
    assert clean_in_place(text) == text


def test_an_item_opening_with_a_roman_label_is_left_alone() -> None:
    text = "The load acts on the beam so that the\n- ii) shear is zero;\n"
    assert clean_in_place(text) == text


def test_a_legend_entry_is_left_alone() -> None:
    text = "The symbols of the formula stand for the\n- d : inner diameter (mm)\n"
    assert clean_in_place(text) == text


def test_an_item_opening_with_a_symbol_in_italics_is_left_alone() -> None:
    text = "The radius of the wheel is equal to the length\n- *x* of the arm.\n"
    assert clean_in_place(text) == text


def test_a_short_entry_that_closes_no_sentence_is_left_alone() -> None:
    text = "Heat and oxidation resistance of the alloy\n\n- thermal control\n"
    assert clean_in_place(text) == text


def test_a_minus_line_inside_a_display_formula_is_left_alone() -> None:
    text = "$$\na + b + c + d\n- e f g h\n$$\n"
    assert clean_in_place(text) == text


def test_a_short_item_that_closes_a_sentence_joins_the_line() -> None:
    text = "Both rods turn about their centres while they\n- swing.\n"
    assert clean_in_place(text) == (
        "Both rods turn about their centres while they swing.\n"
    )


def test_an_entry_closing_on_a_conjunction_keeps_the_next_entry() -> None:
    text = (
        "The method comprises supplying a gas to the chamber; and\n"
        "- discharging the gas from the chamber.\n"
    )
    assert clean_in_place(text) == text


def test_an_item_that_restates_the_line_is_left_alone() -> None:
    text = (
        "Can three forces applied to one solid body be in\n"
        "- can three forces applied to one solid body be in balance?\n"
    )
    assert clean_in_place(text) == text


def test_an_item_under_a_crushed_row_of_entries_is_left_alone() -> None:
    text = "Grade A 70 black • for high temperatures\n- not for hot steam\n"
    assert clean_in_place(text) == text


def test_split_item_join_is_idempotent() -> None:
    text = (
        "The wheel turns at a constant speed when the\n\n"
        "- belt runs on the outer rim.\n"
    )
    once = clean(text)
    assert clean(once) == once
