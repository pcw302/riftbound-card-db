"""Matching text to catalog cards (catalog/match.py): printed codes, typed codes, names and TCGplayer ids.

No OCR model is needed: the text is given as OCR (or a person) would write it.
"""

from pathlib import Path

import pytest

from riftbound_card_db.catalog.match import CardMatcher, catalog_number, name_keys, normalise


@pytest.fixture
def matcher(text_catalog_db: Path) -> CardMatcher:
    return CardMatcher(text_catalog_db)


def test_normalise_and_name_keys() -> None:
    assert normalise("Ava Achjever!") == "avaachjever"
    assert name_keys("Anivia - Primal") == ["aniviaprimal", "anivia", "primal"]
    assert name_keys("Treasure Hunter (Metal)") == ["treasurehunter"]


def test_catalog_number() -> None:
    assert catalog_number("7a") == "007a"
    assert catalog_number("125") == "125"
    assert catalog_number("T03") == "t03"  # not a plain number: kept as printed


def test_code_is_read_despite_ocr_noise(matcher: CardMatcher) -> None:
    assert matcher.cards_for_code("UNL·125/219") == ["c1", "c2"]  # normal printing first
    assert matcher.cards_for_code("UNL D-125 / 219") == ["c1", "c2"]  # stray letters and spaces
    assert matcher.cards_for_code("OGN • 42a/298") == ["c4"]  # number padded to 042a


def test_promo_marker_puts_the_promo_first(matcher: CardMatcher) -> None:
    assert matcher.cards_for_code("UNL·125/219·P·EN") == ["c2", "c1"]


def test_misread_code_matches_nothing(matcher: CardMatcher) -> None:
    assert matcher.cards_for_code("UNL·125/218") == []  # wrong total: not a real code
    assert matcher.cards_for_code("no code here") == []


def test_typed_code_without_total(matcher: CardMatcher) -> None:
    assert matcher.cards_for_set_number("OGN", "148") == ["c3"]
    assert matcher.cards_for_set_number("ogn", "42a") == ["c4"]
    assert matcher.cards_for_set_number("SFD", "T03") == ["c6"]
    assert matcher.cards_for_set_number("OGN", "999") == []


def test_name_is_matched_forgivingly(matcher: CardMatcher) -> None:
    card_ids, line, similarity = matcher.cards_for_name_fragment(["UNIT", "Lunar Bo0n"])
    assert card_ids == ["c1", "c2"]
    assert line == "Lunar Bo0n"
    assert similarity >= 0.8


def test_short_fragments_must_match_exactly(matcher: CardMatcher) -> None:
    assert matcher.cards_for_name_fragment(["(hu nr)"])[0] == []  # "hunr" is 0.8 similar to "hunter", but too short
    assert matcher.cards_for_name_fragment(["Anivia"])[0] == ["c3"]  # 6 letters, exact: fine


def test_full_name_is_exact(matcher: CardMatcher) -> None:
    assert matcher.cards_for_full_name("anivia - primal") == ["c3"]  # case and punctuation don't matter
    assert matcher.cards_for_full_name("Calm Rune (Alternate Art)") == ["c4"]
    assert matcher.cards_for_full_name("Anivia") == []  # part of a name is not the name (unlike OCR)


def test_close_full_names_suggest_typos(matcher: CardMatcher) -> None:
    assert matcher.close_full_names("Anivia - Primel") == ["c3"]
    assert matcher.close_full_names("Something else entirely") == []


def test_tcgplayer_id_can_be_two_cards(matcher: CardMatcher) -> None:
    assert matcher.cards_for_tcgplayer_id(1001) == ["c1", "c2"]
    assert matcher.cards_for_tcgplayer_id("1003") == ["c3"]
    assert matcher.cards_for_tcgplayer_id(424242) == []
