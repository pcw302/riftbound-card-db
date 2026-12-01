"""The Cards page's filters (catalog/browse.py), on a small built catalog."""

from pathlib import Path

import pytest

from conftest import BASE_SET, make_card, write_raw
from riftbound_card_db.catalog import browse
from riftbound_card_db.catalog.browse import CatalogFilters
from riftbound_card_db.catalog.build import build_db
from riftbound_card_db.catalog.checks import validate_raw
from riftbound_card_db.catalog.prices import CardPrice, FinishPrice


@pytest.fixture
def catalog_db(tmp_path: Path) -> Path:
    cards = [
        make_card(1, name="Loyal Pup", **{"classification.domain": ["Calm"], "tags": ["Dog"],
                                          "attributes.energy": 2, "attributes.might": 3}),
        make_card(2, name="Fury Bolt", **{"classification.type": "Spell", "classification.rarity": "Rare",
                                          "attributes.energy": 1, "attributes.might": None,
                                          "text.plain": "Deal 3 to a unit."}),
        make_card(3, name="Big Brute", **{"classification.rarity": "Epic", "classification.domain": ["Body", "Fury"],
                                          "classification.supertype": "Champion",
                                          "attributes.energy": 6, "attributes.might": 6}),
        make_card(4, name="Calm Rune", **{"classification.type": "Rune", "classification.domain": ["Calm"],
                                          "attributes.energy": None, "attributes.might": None}),
    ]
    db_path = tmp_path / "catalog.db"
    build_db(validate_raw(write_raw(tmp_path / "raw", cards, total=4)), db_path)
    return db_path


def ids(catalog_db: Path, **query: list[str]) -> list[str]:
    return [c.card.id for c in browse.find_cards(catalog_db, CatalogFilters.from_query(query))]


def test_no_filters_lists_every_card_in_set_order(catalog_db: Path) -> None:
    assert ids(catalog_db) == ["c1", "c2", "c3", "c4"]


def test_name_search_and_card_text(catalog_db: Path) -> None:
    assert ids(catalog_db, q=["pup"]) == ["c1"]
    assert ids(catalog_db, q=["deal 3"]) == []  # only the name, unless asked
    assert ids(catalog_db, q=["deal 3"], in_text=["1"]) == ["c2"]
    assert ids(catalog_db, q=["%"]) == []  # LIKE's wildcard is searched for literally


def test_several_domains_match_any_and_filters_combine(catalog_db: Path) -> None:
    assert ids(catalog_db, domain=["Fury"]) == ["c2", "c3"]
    assert ids(catalog_db, domain=["Body", "Calm"]) == ["c1", "c3", "c4"]
    assert ids(catalog_db, domain=["Fury"], rarity=["Epic"]) == ["c3"]
    assert ids(catalog_db, type=["Unit"], supertype=["Champion"]) == ["c3"]
    assert ids(catalog_db, tag=["Dog"]) == ["c1"]
    assert ids(catalog_db, set=["tst"]) == ["c1", "c2", "c3", "c4"]


def test_number_ranges_leave_out_cards_without_the_number(catalog_db: Path) -> None:
    assert ids(catalog_db, energy_min=["2"]) == ["c1", "c3"]
    assert ids(catalog_db, energy_max=["2"]) == ["c1", "c2"]  # the rune has no energy
    assert ids(catalog_db, might_min=["6"], might_max=["3"]) == ["c1", "c3"]  # swapped bounds are put right


def test_bad_values_are_dropped_not_refused() -> None:
    f = CatalogFilters.from_query({"domain": ["Purple"], "type": ["Wizard"], "sort": ["?"],
                                   "energy_min": ["lots"], "might_max": ["500"], "page": ["-3"]})
    assert (f.domains, f.type, f.sort, f.page) == (frozenset(), "", "set", 1)
    assert f.ranges == {"might": (None, browse.STAT_LIMIT)}
    assert f.count == 1


def test_owned_filter_sorting_and_pages(catalog_db: Path) -> None:
    cards = browse.find_cards(catalog_db, CatalogFilters())
    assert [c.card.id for c in browse.keep_owned(cards, {"c2"}, "owned")] == ["c2"]
    assert [c.card.id for c in browse.keep_owned(cards, {"c2"}, "missing")] == ["c1", "c3", "c4"]
    assert [c.card.id for c in browse.sort_cards(cards, "energy", {})] == ["c2", "c1", "c3", "c4"]
    assert [c.card.id for c in browse.sort_cards(cards, "might", {})] == ["c3", "c1", "c2", "c4"]
    assert [c.card.id for c in browse.sort_cards(cards, "name", {})] == ["c3", "c4", "c2", "c1"]
    prices = {"c4": CardPrice("1004", {"foil": FinishPrice(9.0, None, None)}),  # foil only: its foil price
              "c1": CardPrice("1001", {"normal": FinishPrice(1.0, None, None), "foil": FinishPrice(20.0, None, None)})}
    assert [c.card.id for c in browse.sort_cards(cards, "price", prices)] == ["c4", "c1", "c2", "c3"]
    page = browse.page_of(cards, 9, size=3)  # past the end: the last page
    assert (page.number, page.pages, [c.card.id for c in page.cards]) == (2, 2, ["c4"])


def test_set_order_puts_runes_battlefields_and_special_printings_last(tmp_path: Path) -> None:
    cards = [
        make_card(1, name="Calm Rune", **{"classification.type": "Rune"}),
        make_card(2, name="Loyal Pup (Alternate Art)", **{"metadata.alternate_art": True}),
        make_card(3, name="Grand Plaza", **{"classification.type": "Battlefield", "orientation": "landscape"}),
        make_card(4, name="Loyal Pup"),
        make_card(5, name="Calm Rune (Metal)", **{"classification.type": "Rune"}),  # a tag, no flag
        make_card(6, name="Baron (Ultimate)"),
        make_card(7, name="Big Brute", riftbound_id="tst-007-006"),  # number above the set's total
    ]
    for card in cards[:6]:
        card["riftbound_id"] = card["riftbound_id"].replace("-003", "-006")  # a set of 6, as printed
    db_path = tmp_path / "catalog.db"
    build_db(validate_raw(write_raw(tmp_path / "raw", cards, total=7)), db_path)
    found = browse.find_cards(db_path, CatalogFilters())
    special = browse.SECTIONS[1]
    assert [(c.card.id, c.section) for c in found] == [
        ("c4", "Cards"), ("c2", special), ("c5", special), ("c6", special), ("c7", special),
        ("c1", "Runes"), ("c3", "Battlefields"),
    ]


def test_basic_runes_of_every_set_are_one_entry_at_the_bottom(tmp_path: Path) -> None:
    old, new = dict(BASE_SET), dict(BASE_SET, set_id="NEW", name="New Set", published_on="2027-01-01T00:00:00")
    cards = [
        make_card(1, name="Fury Rune", **{"classification.type": "Rune"}),
        make_card(2, name="Old Unit"),
        make_card(3, name="Old Field", **{"classification.type": "Battlefield", "orientation": "landscape"}),
        make_card(4, name="Fury Rune", **{"classification.type": "Rune", "set.set_id": "NEW"}),
        make_card(5, name="Fury Rune (Alternate Art)", **{"classification.type": "Rune", "set.set_id": "NEW",
                                                          "metadata.alternate_art": True}),
        make_card(6, name="New Unit", **{"set.set_id": "NEW"}),
    ]
    for card in cards:
        card["riftbound_id"] = card["riftbound_id"].replace("-003", "-009")
    old["card_count"], new["card_count"] = 3, 3
    db_path = tmp_path / "catalog.db"
    build_db(validate_raw(write_raw(tmp_path / "raw", cards, sets=[old, new], total=6)), db_path)
    found = browse.find_cards(db_path, CatalogFilters())
    # Newest set first; the alternate-art rune stays with that set's special printings.
    assert [c.card.id for c in found] == ["c6", "c5", "c2", "c4", "c3"]
    rune = found[3]
    assert rune.ids == ("c4", "c1")  # the newest printing is the one shown
    assert [c.card.id for c in browse.keep_owned(found, {"c1"}, "owned")] == ["c4"]  # an older printing counts
    assert browse.rune_printings(db_path, rune.card) == ("c4", "c1")
    assert browse.rune_printings(db_path, found[0].card) == ()


def test_card_facts_and_tags(catalog_db: Path) -> None:
    facts = browse.card_facts(catalog_db, "c3")
    assert facts is not None
    assert (facts.supertype, facts.energy, facts.might) == ("Champion", 6, 6)
    assert browse.card_facts(catalog_db, "nope") is None
    assert "Dog" in browse.all_tags(catalog_db)


def test_the_unfiltered_list_is_kept_until_the_catalog_changes(catalog_db: Path, tmp_path: Path) -> None:
    first = browse.find_cards(catalog_db, CatalogFilters())
    again = browse.find_cards(catalog_db, CatalogFilters())
    assert again == first and again is not first  # the same cards, but each caller gets its own list
    again.clear()  # a caller changing its list doesn't change what others get
    assert browse.find_cards(catalog_db, CatalogFilters()) == first
    # `update` replaces catalog.db: the new catalog is read, not the remembered one
    build_db(validate_raw(write_raw(tmp_path / "raw2", [make_card(1, name="Only Card")])), catalog_db, allow_shrink=True)
    assert [c.card.name for c in browse.find_cards(catalog_db, CatalogFilters())] == ["Only Card"]
