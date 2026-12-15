"""Saved decks (collection/decks.py) and the catalog read behind them (decks/cards.py)."""

import sqlite3
from pathlib import Path

import pytest

from riftbound_card_db.catalog import browse
from riftbound_card_db.catalog.lookup import CardInfo
from riftbound_card_db.collection import db, decks
from riftbound_card_db.decks.cards import DeckCatalog, load_deck_catalog, one_per_name
from riftbound_card_db.decks.rules import DeckCard
from riftbound_card_db.errors import NotFound, PermissionDenied, PipelineError


@pytest.fixture
def catalog(deck_catalog_db: Path) -> DeckCatalog:
    return load_deck_catalog(deck_catalog_db)


@pytest.fixture
def con(tmp_path: Path) -> sqlite3.Connection:
    con = db.connect(tmp_path / "collection.db")
    db.add_user(con, "bob")
    return con


def users(con: sqlite3.Connection) -> tuple[int, int]:
    return db.user_id(con, "me"), db.user_id(con, "bob")


def test_catalog_read_uses_deck_names(catalog: DeckCatalog) -> None:
    assert catalog.cards["d3"].name == "Jinx - Rebel"  # the Metal printing has the plain name
    assert catalog.cards["d1"].type == "Legend" and catalog.cards["d1"].domains == ("Chaos", "Fury")
    assert catalog.cards["d2"].tags == ("Jinx", "Zaun")
    assert catalog.champion_names == frozenset({"jinx", "vi", "neeko"})


def printing(card_id: str, set_id: str, section: str = browse.SECTIONS[0]) -> browse.CatalogCard:
    info = CardInfo(card_id, "Heimerdinger - Inventor", set_id, 111, "Rare", "Unit", "", ("Mind",))
    return browse.CatalogCard(info, energy=3, might=3, power=None, section=section)


@pytest.mark.parametrize("found, wanted", [
    # A judge promo is listed first (its set is newer) but costs $388, the ordinary card $0.27.
    ([printing("judge", "JDG"), printing("alt", "OGN", browse.SECTIONS[1]), printing("ordinary", "OGN")], "ordinary"),
    ([printing("alt", "OGN", browse.SECTIONS[1]), printing("promo", "OPP")], "promo"),  # no ordinary printing
    ([printing("alt", "OGN", browse.SECTIONS[1])], "alt"),
    ([printing("newer", "VEN"), printing("older", "OGN")], "newer"),
])
def test_one_per_name_prefers_the_ordinary_printing(found: list[browse.CatalogCard], wanted: str) -> None:
    cards = {c.card.id: DeckCard(c.card.id, c.card.name, "Unit", None, ("Mind",), (), 3) for c in found}
    kept = one_per_name(found, DeckCatalog(cards, frozenset()))
    assert [c.card.id for c in kept] == [wanted]


def test_create_change_and_read(con: sqlite3.Connection, catalog: DeckCatalog) -> None:
    me, _ = users(con)
    deck_id = decks.create_deck(con, me, "  Jinx   aggro ", catalog, {"legend": {"d1": 1}})
    assert decks.change_copies(con, me, deck_id, "main", "d7", 1, catalog) == 1
    assert decks.change_copies(con, me, deck_id, "main", "d7", 2, catalog) == 3
    decks.set_single(con, me, deck_id, "champion", "d2", catalog)
    decks.change_copies(con, me, deck_id, "champion", "d4", 1, catalog)  # replaces the champion
    deck = decks.get_deck(con, me, deck_id)
    assert deck.name == "Jinx aggro" and not deck.public
    assert deck.cards == {"legend": {"d1": 1}, "main": {"d7": 3}, "champion": {"d4": 1}}
    assert decks.change_copies(con, me, deck_id, "main", "d7", -3, catalog) == 0
    assert "main" not in decks.get_deck(con, me, deck_id).cards


@pytest.mark.parametrize("section, card_id, wanted", [
    ("main", "d10", "Fury Rune is a Rune; it can't go in the main deck"),
    ("rune", "d7", "Fury Brawler is a Unit"),
    ("legend", "d2", "can't go in the legend"),
    ("main", "nope", "'nope' is not in the card catalog"),
])
def test_impossible_cards_are_refused(con: sqlite3.Connection, catalog: DeckCatalog, section: str, card_id: str,
                                      wanted: str) -> None:
    me, _ = users(con)
    deck_id = decks.create_deck(con, me, "Deck", catalog)
    with pytest.raises(PipelineError, match=wanted):
        decks.change_copies(con, me, deck_id, section, card_id, 1, catalog)


def test_row_limit_and_names(con: sqlite3.Connection, catalog: DeckCatalog) -> None:
    me, _ = users(con)
    with pytest.raises(PipelineError, match="needs a name"):
        decks.create_deck(con, me, "   ", catalog)
    with pytest.raises(PipelineError, match="at most 60"):
        decks.create_deck(con, me, "x" * 61, catalog)
    deck_id = decks.create_deck(con, me, "Deck", catalog, {"rune": {"d10": 12}})
    with pytest.raises(PipelineError, match="Use 1 to 12 copies"):
        decks.change_copies(con, me, deck_id, "rune", "d10", 1, catalog)


def test_private_decks_are_invisible_to_others(con: sqlite3.Connection, catalog: DeckCatalog) -> None:
    me, bob = users(con)
    deck_id = decks.create_deck(con, me, "Secret", catalog, {"main": {"d7": 2}})
    for attempt in (
        lambda: decks.get_deck(con, bob, deck_id),
        lambda: decks.change_copies(con, bob, deck_id, "main", "d7", 1, catalog),
        lambda: decks.copy_deck(con, bob, deck_id, catalog),
        lambda: decks.delete_deck(con, bob, deck_id),
    ):
        with pytest.raises(NotFound):
            attempt()
    assert decks.community_decks(con, bob) == []


def test_public_decks_can_be_seen_and_copied_but_not_changed(con: sqlite3.Connection, catalog: DeckCatalog) -> None:
    me, bob = users(con)
    deck_id = decks.create_deck(con, me, "Jinx aggro", catalog, {"main": {"d7": 2}}, "Fast.")
    decks.update_details(con, me, deck_id, "Jinx aggro", "Fast.", public=True)
    assert decks.get_deck(con, bob, deck_id).owner_name == "me"
    assert [d.id for d in decks.community_decks(con, bob)] == [deck_id]
    assert decks.community_decks(con, me) == []  # your own decks are under "My decks"
    with pytest.raises(PermissionDenied, match="Copy it"):
        decks.change_copies(con, bob, deck_id, "main", "d7", 1, catalog)
    with pytest.raises(PermissionDenied):
        decks.update_details(con, bob, deck_id, "Mine now", "", public=True)

    copy_id = decks.copy_deck(con, bob, deck_id, catalog)
    copy = decks.get_deck(con, bob, copy_id)
    assert (copy.owner_name, copy.name, copy.public, copy.cards) == ("bob", "Jinx aggro (copy)", False, {"main": {"d7": 2}})


def test_delete_and_delete_user(con: sqlite3.Connection, catalog: DeckCatalog) -> None:
    me, bob = users(con)
    gone = decks.create_deck(con, me, "Old", catalog, {"main": {"d7": 1}})
    decks.delete_deck(con, me, gone)
    with pytest.raises(NotFound):
        decks.get_deck(con, me, gone)
    decks.create_deck(con, bob, "Bob's", catalog, {"main": {"d7": 1}})
    db.delete_user(con, "bob")
    assert con.execute("SELECT count(*) FROM saved_decks").fetchone()[0] == 0
    assert con.execute("SELECT count(*) FROM saved_deck_cards").fetchone()[0] == 0


def test_my_decks_newest_change_first(con: sqlite3.Connection, catalog: DeckCatalog) -> None:
    me, _ = users(con)
    first = decks.create_deck(con, me, "First", catalog)
    second = decks.create_deck(con, me, "Second", catalog)
    decks.change_copies(con, me, first, "main", "d7", 1, catalog)
    assert [d.id for d in decks.my_decks(con, me)] == [first, second]
