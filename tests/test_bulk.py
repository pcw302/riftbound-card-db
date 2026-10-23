"""Bulk add (collection/bulk.py): reading pasted lists and CSV files, then matching each line to cards.

docs/bulk-add-plan.md describes the feature. No OCR or model is involved: only the catalog.
"""

from pathlib import Path

import pytest

from conftest import BASE_SET, make_card, write_raw
from riftbound_card_db.catalog.match import CardMatcher
from riftbound_card_db.collection.bulk import (
    CHECK, EXACT, NOT_FOUND, Line, match_lines, read_csv, read_text,
)
from riftbound_card_db.errors import PipelineError


@pytest.fixture
def matcher(tmp_path: Path) -> CardMatcher:
    """Jinx in four printings over two sets, plus a few single cards."""
    from riftbound_card_db.catalog.build import build_db
    from riftbound_card_db.catalog.checks import validate_raw

    newer_set = dict(BASE_SET, id="s2", name="Newer Set", set_id="NEW", published_on="2026-05-01T00:00:00")
    cards = [
        make_card(1, name="Jinx - Loose Cannon (Metal)", riftbound_id="opp-251-298", tcgplayer_id="501"),
        make_card(2, name="Jinx - Loose Cannon", riftbound_id="opp-251-298", tcgplayer_id="502"),
        make_card(3, name="Jinx - Loose Cannon", riftbound_id="ogn-251-298", tcgplayer_id="503"),
        make_card(4, name="Jinx - Loose Cannon (Signature)", riftbound_id="ogn-301*-298", tcgplayer_id="504"),
        make_card(5, name="Body Rune", riftbound_id="ogn-007-298", tcgplayer_id="505"),
        make_card(6, name="Body Rune", riftbound_id="new-007-221", tcgplayer_id="506", **{"set.set_id": "NEW"}),
        make_card(7, name="Lunar Boon", riftbound_id="unl-125-219", tcgplayer_id="777"),
        make_card(8, name="Lunar Boon (Alternate Art)", riftbound_id="unl-125a-219", tcgplayer_id="777"),
        make_card(9, name="Sigil of the Storm", riftbound_id="sfd-t03", tcgplayer_id=None),
    ]
    path = tmp_path / "catalog.db"
    build_db(validate_raw(write_raw(tmp_path / "raw", cards, sets=[dict(BASE_SET), newer_set])), path)
    return CardMatcher(path)


# --- Reading a pasted list ---------------------------------------------------------------


def test_quantity_in_every_common_form() -> None:
    lines = read_text("3 Jinx - Loose Cannon\n3x Jinx - Loose Cannon\nJinx - Loose Cannon x3\nJinx - Loose Cannon 3x")
    assert [(line.quantity, line.query) for line in lines] == [(3, "Jinx - Loose Cannon")] * 4


def test_no_quantity_means_one() -> None:
    assert read_text("Lunar Boon")[0].quantity == 1


def test_finish_word_anywhere_means_foil() -> None:
    lines = read_text("2 Lunar Boon foil\nFoil Lunar Boon\nLunar Boon (foil)\nLunar Boon *F*\nLunar Boon")
    assert [line.finish for line in lines] == ["foil", "foil", "foil", "foil", "normal"]
    assert {line.query for line in lines} == {"Lunar Boon"}


def test_blank_lines_and_comments_are_skipped() -> None:
    lines = read_text("# Champions\n\n// deck: aggro\n  Lunar Boon  \n")
    assert [line.query for line in lines] == ["Lunar Boon"]
    assert lines[0].number == 4  # the line number in what was pasted, for messages


def test_typed_codes_are_recognised() -> None:
    lines = read_text("OGN-202\nOGN 202/298\nogn·202/298\n2 UNL-125\nSFD T03\nogn 7a")
    assert [(line.quantity, line.set_code, line.card_number) for line in lines] == [
        (1, "OGN", "202"), (1, "OGN", "202"), (1, "OGN", "202"), (2, "UNL", "125"), (1, "SFD", "T03"), (1, "OGN", "7a"),
    ]


def test_too_many_copies_on_one_line_is_refused() -> None:
    with pytest.raises(PipelineError, match="Line 2") as error:
        read_text("Lunar Boon\n1000 Lunar Boon")
    assert "999" in error.value.fix


def test_too_many_lines_is_refused() -> None:
    with pytest.raises(PipelineError, match="5,000") as error:
        read_text("Lunar Boon\n" * 5001)
    assert "Split" in error.value.fix


# --- Reading a CSV file ------------------------------------------------------------------


def test_tcgplayer_export_columns() -> None:
    data = (
        "﻿Quantity,Name,Simple Name,Set,Card Number,Rarity,Printing,Condition,Product ID\r\n"
        '2,"Jinx - Loose Cannon","Jinx Loose Cannon",Origins,251/298,Epic,Foil,Near Mint,503\r\n'
        "1,Lunar Boon,Lunar Boon,Unleashed,125/219,Common,Normal,Near Mint,777\r\n"
    ).encode("utf-8")
    lines, ignored = read_csv(data)
    assert [(line.quantity, line.finish, line.query, line.tcgplayer_id) for line in lines] == [
        (2, "foil", "Jinx - Loose Cannon", "503"), (1, "normal", "Lunar Boon", "777"),
    ]
    assert lines[0].card_number == "251"  # "/298" (the set's total) is dropped
    assert ignored == ["Simple Name", "Rarity", "Condition"]


def test_csv_without_quantity_column_means_one_each() -> None:
    lines, _ = read_csv(b"name,set code,number\nLunar Boon,UNL,125\n")
    assert (lines[0].quantity, lines[0].set_code, lines[0].card_number) == (1, "UNL", "125")


def test_csv_that_is_not_utf8_is_refused() -> None:
    with pytest.raises(PipelineError, match="UTF-8"):
        read_csv("Name\nPokémon".encode("utf-16"))


def test_csv_without_a_card_column_is_refused() -> None:
    with pytest.raises(PipelineError, match="column") as error:
        read_csv(b"Quantity,Condition\n2,Near Mint\n")
    assert "Name" in error.value.fix


# --- Matching ----------------------------------------------------------------------------


def one(matcher: CardMatcher, **fields: str) -> tuple[str, list[str]]:
    """Match a single line: (status, card ids)."""
    match = match_lines([Line(number=1, text="typed", quantity=1, finish="normal", **fields)], matcher)[0]
    return match.status, match.card_ids


def test_tcgplayer_product_id_is_exact(matcher: CardMatcher) -> None:
    assert one(matcher, tcgplayer_id="503") == (EXACT, ["c3"])


def test_tcgplayer_product_shared_by_two_cards_is_a_choice(matcher: CardMatcher) -> None:
    assert one(matcher, tcgplayer_id="777") == (CHECK, ["c7", "c8"])


def test_typed_code_is_exact(matcher: CardMatcher) -> None:
    assert one(matcher, set_code="OGN", card_number="251") == (EXACT, ["c3"])
    assert one(matcher, set_code="SFD", card_number="T03") == (EXACT, ["c9"])


def test_exact_name_of_one_printing_is_exact(matcher: CardMatcher) -> None:
    assert one(matcher, query="sigil of the STORM!") == (EXACT, ["c9"])
    assert one(matcher, query="Jinx - Loose Cannon (Metal)") == (EXACT, ["c1"])


def test_name_with_several_printings_lists_the_plain_one_first(matcher: CardMatcher) -> None:
    # Plain printings before tagged ones, normal sets before promo ones, newest set first.
    assert one(matcher, query="Jinx - Loose Cannon") == (CHECK, ["c3", "c2", "c4", "c1"])
    assert one(matcher, query="Body Rune") == (CHECK, ["c6", "c5"])


def test_close_name_is_check_never_exact(matcher: CardMatcher) -> None:
    status, card_ids = one(matcher, query="Lunar Bon")
    assert status == CHECK
    assert card_ids[0] == "c7"


def test_unknown_card_is_not_found(matcher: CardMatcher) -> None:
    assert one(matcher, query="Pikachu") == (NOT_FOUND, [])


def test_falls_back_from_unknown_product_id_to_name(matcher: CardMatcher) -> None:
    # A CSV from an older catalog: the product id is unknown here, the name still matches.
    assert one(matcher, tcgplayer_id="999999", query="Sigil of the Storm") == (EXACT, ["c9"])


def test_a_line_of_text_matches_end_to_end(matcher: CardMatcher) -> None:
    matches = match_lines(read_text("3x OGN-251 foil\nJinx - Loose Cannon (Signature)\nnonsense card"), matcher)
    assert [(m.line.quantity, m.line.finish, m.status, m.card_ids) for m in matches] == [
        (3, "foil", EXACT, ["c3"]), (1, "normal", EXACT, ["c4"]), (1, "normal", NOT_FOUND, []),
    ]


def test_best_guess_is_never_a_close_name(matcher: CardMatcher) -> None:
    exact, printings, close, missing = match_lines(read_text("OGN-251\nJinx - Loose Cannon\nLunar Bon\nPikachu"), matcher)
    assert exact.best_guess == "c3"
    assert printings.best_guess == "c3"  # several printings: the likeliest one
    assert close.best_guess is None  # a typo might be another card: the person must pick it
    assert missing.best_guess is None
