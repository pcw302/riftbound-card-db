"""Reading card details from the catalog (catalog/lookup.py)."""

from pathlib import Path

from conftest import make_card, write_raw
from riftbound_card_db.catalog.build import build_db
from riftbound_card_db.catalog.checks import validate_raw
from conftest import BASE_SET
from riftbound_card_db.catalog.lookup import all_sets, card_details, cards_in_set, placeholders, search_by_name


def test_placeholders() -> None:
    assert placeholders(3) == "?,?,?"


def test_details_and_search_include_domains(tmp_path: Path) -> None:
    cards = [make_card(1, name="Two Domains", **{"classification.domain": ["Order", "Calm"]}), make_card(2, name="One")]
    catalog_db = tmp_path / "catalog.db"
    build_db(validate_raw(write_raw(tmp_path / "raw", cards)), catalog_db)
    details = card_details(catalog_db, ["c1", "c2", "c1", "nope"])
    assert set(details) == {"c1", "c2"}  # repeats counted once, unknown ids absent
    assert details["c1"].domains == ("Calm", "Order")  # alphabetical
    assert details["c2"].domains == ("Fury",)
    [found] = search_by_name(catalog_db, "two")
    assert found.domains == ("Calm", "Order")


def test_sets_newest_first_and_their_cards_in_number_order(tmp_path: Path) -> None:
    newer = dict(BASE_SET, id="s2", name="Newer Set", set_id="NEW", published_on="2026-05-01T00:00:00")
    cards = [make_card(2, name="Second"), make_card(1, name="First"),
             make_card(3, name="New One", **{"set.set_id": "NEW"})]
    catalog_db = tmp_path / "catalog.db"
    build_db(validate_raw(write_raw(tmp_path / "raw", cards, sets=[dict(BASE_SET), newer])), catalog_db)
    assert [(s.set_id, s.name, s.cards) for s in all_sets(catalog_db)] == [("NEW", "Newer Set", 1), ("TST", "Test Set", 2)]
    assert [card.name for card in cards_in_set(catalog_db, "TST")] == ["First", "Second"]
    assert cards_in_set(catalog_db, "nope") == []
