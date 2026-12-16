"""Decklist text (decks/text.py) and what a deck costs to finish (decks/summary.py)."""

from dataclasses import replace
from pathlib import Path

import pytest

from riftbound_card_db.catalog.match import CardMatcher
from riftbound_card_db.decks.cards import DeckCatalog, basic_runes, load_deck_catalog
from riftbound_card_db.decks.summary import deck_stats, runes_by_power, split_runes, summarise
from riftbound_card_db.decks.text import export_text, import_text
from riftbound_card_db.errors import PipelineError

# d1 Legend Jinx (Chaos, Fury); d2 Jinx - Rebel, d3 its Metal printing; d4 Jinx, Demolitionist;
# d6 Signature spell; d7 Fury Brawler; d8 Chaos Trick; d10 Fury Rune; d11 Chaos Rune; d13-d15 battlefields.
DECK = {
    "legend": {"d1": 1},
    "champion": {"d2": 1},
    "main": {"d3": 2, "d7": 3, "d8": 3},
    "battlefield": {"d13": 1, "d14": 1, "d15": 1},
    "rune": {"d10": 6, "d11": 6},
    "sideboard": {"d4": 2},
}


@pytest.fixture
def catalog(deck_catalog_db: Path) -> DeckCatalog:
    return load_deck_catalog(deck_catalog_db)


def test_export_groups_printings_by_name(catalog: DeckCatalog) -> None:
    assert export_text(DECK, catalog) == (
        "Legend:\n1 Jinx - Loose Cannon\n\n"
        "Champion:\n1 Jinx - Rebel\n\n"
        "Main Deck:\n3 Chaos Trick\n3 Fury Brawler\n2 Jinx - Rebel\n\n"
        "Battlefields:\n1 Battlefield One\n1 Battlefield Three\n1 Battlefield Two\n\n"
        "Runes:\n6 Chaos Rune\n6 Fury Rune\n\n"
        "Sideboard:\n2 Jinx, Demolitionist\n"
    )


def test_export_then_import_gives_the_same_deck(catalog: DeckCatalog, deck_catalog_db: Path) -> None:
    again = import_text(export_text(DECK, catalog), CardMatcher(deck_catalog_db), catalog)
    # The Metal copies come back as the ordinary printing: a list names cards, not printings.
    assert again.cards == {**DECK, "main": {"d2": 2, "d7": 3, "d8": 3}} and again.problems == []


def test_import_without_headers_sorts_by_type_and_finds_the_champion(catalog: DeckCatalog, deck_catalog_db: Path) -> None:
    text = "1 Jinx, Loose Cannon\n3x Jinx - Rebel\nFury Brawler x2\n// a comment\n6 Fury Rune\n1 Battlefield One\n"
    deck = import_text(text, CardMatcher(deck_catalog_db), catalog).cards
    assert deck == {"legend": {"d1": 1}, "champion": {"d2": 1}, "main": {"d2": 2, "d7": 2},
                    "rune": {"d10": 6}, "battlefield": {"d13": 1}}


def test_bad_lines_are_kept_to_fix_and_the_rest_imported(catalog: DeckCatalog, deck_catalog_db: Path) -> None:
    text = "Main Deck:\n3 Fury Brawlr\n2 Nothing Like It\n3 Chaos Trick\n0 Fury Brawler\n"
    read = import_text(text, CardMatcher(deck_catalog_db), catalog)
    assert read.cards == {"main": {"d8": 3}}
    assert [(p.section, p.line) for p in read.problems] == [  # in the list's order
        ("main", "3 Fury Brawlr"), ("main", "2 Nothing Like It"), ("main", "0 Fury Brawler")]
    assert read.problems[0].message == "This didn't match a card. Did you mean Fury Brawler?"
    assert read.problems[2].message == "Line 5 asks for 0 copies. Use a number from 1 to 999 for each line."


def test_a_list_where_nothing_matches_is_refused(catalog: DeckCatalog, deck_catalog_db: Path) -> None:
    with pytest.raises(PipelineError) as raised:
        import_text("3 Fury Brawlr\n2 Nothing Like It\n", CardMatcher(deck_catalog_db), catalog)
    assert raised.value.message == ("None of the lines matched a card: “3 Fury Brawlr”: This didn't match a card. "
                                    "Did you mean Fury Brawler?; “2 Nothing Like It”: This didn't match a card.")


def test_import_of_nothing_is_refused(catalog: DeckCatalog, deck_catalog_db: Path) -> None:
    with pytest.raises(PipelineError, match="no cards"):
        import_text("Legend:\n\n# nothing\n", CardMatcher(deck_catalog_db), catalog)


def test_summary_by_name_with_an_unpriced_card(catalog: DeckCatalog) -> None:
    # Owned: 1 ordinary + 1 Metal Jinx - Rebel (2 of the 3 needed), 5 Fury Rune (6 needed).
    owned = {"d2": 1, "d3": 1, "d10": 5, "d7": 9}
    cheapest = {"Jinx - Rebel": 4.0, "Fury Rune": 0.1, "Chaos Trick": 0.5}  # Fury Brawler etc. unpriced
    summary = summarise(DECK, catalog, owned, cheapest)
    rebel = summary.rows["Jinx - Rebel"]
    assert (rebel.needed, rebel.owned, rebel.missing, rebel.missing_cost) == (3, 2, 1, 4.0)
    assert summary.rows["Fury Brawler"].missing == 0  # 9 owned, 3 needed
    assert "Fury Rune" not in summary.rows  # runes are never counted
    assert summary.needed == 1 + 3 + 6 + 3 + 2
    # Missing: 1 Rebel ($4), 3 Chaos Trick ($1.50), and unpriced: Legend 1, battlefields 3, Demolitionist 2.
    assert summary.missing_cost == 5.5
    assert summary.unpriced_missing == 1 + 3 + 2
    assert summary.missing == 1 + 3 + 6
    assert summary.have == summary.needed - summary.missing


def test_stats_and_rune_split(catalog: DeckCatalog, deck_catalog_db: Path) -> None:
    stats = deck_stats(DECK, catalog)
    assert dict(stats.curve)["2"] == 9  # every test card costs 2 energy
    assert stats.types == {"Unit": 6, "Spell": 3}
    assert stats.domains == {"Chaos": 3, "Fury": 6}
    runes = basic_runes(deck_catalog_db)
    assert runes == {"Fury": "d10", "Chaos": "d11", "Calm": "d12"}
    assert split_runes(("Chaos", "Fury"), runes) == {"d11": 6, "d10": 6}
    assert split_runes(("Fury",), runes) == {"d10": 12}
    assert split_runes(("Order",), runes) == {}


@pytest.mark.parametrize(("fury", "chaos", "both", "expected"), [
    (4, 1, 0, (10, 2)),  # 80% Fury: 9.6 runes, rounded up
    (1, 4, 0, (2, 10)),
    (3, 3, 0, (6, 6)),
    (30, 1, 0, (11, 1)),  # 97% would round up to all 12, but Chaos has a cost to pay
    (2, 0, 0, (12, 0)),
    (2, 0, 2, (9, 3)),  # a two-domain card counts half for each
    (0, 0, 0, (6, 6)),  # no power costs: even
])
def test_runes_follow_the_power_costs(catalog: DeckCatalog, fury: int, chaos: int, both: int, expected: tuple[int, int]) -> None:
    cards = dict(catalog.cards)
    for card_id, power in (("d7", fury), ("d8", chaos), ("d6", both)):  # Fury, Chaos, Chaos + Fury
        cards[card_id] = replace(cards[card_id], power=power)
    deck = {"main": {"d7": 1, "d8": 1, "d6": 1}, "sideboard": {"d7": 3}}  # the sideboard doesn't count
    runes = runes_by_power(deck, replace(catalog, cards=cards), ("Chaos", "Fury"), {"Fury": "d10", "Chaos": "d11"})
    assert (runes.get("d10", 0), runes.get("d11", 0)) == expected


def test_a_special_printing_is_imported_as_the_ordinary_one(catalog: DeckCatalog, deck_catalog_db: Path) -> None:
    deck = import_text("Main Deck:\n2 Jinx - Rebel (Metal)\n1 Jinx - Rebel\n", CardMatcher(deck_catalog_db), catalog).cards
    assert deck == {"main": {"d2": 3}}  # d3 is the Metal printing
