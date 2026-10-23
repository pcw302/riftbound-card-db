"""Key cards (collection/key_cards.py): the expensive cards a user owns, for recommending decks."""

from pathlib import Path

import pytest

from conftest import fake_tcgcsv, make_card, write_raw
from riftbound_card_db.catalog.build import build_db
from riftbound_card_db.catalog.checks import validate_raw
from riftbound_card_db.catalog.prices import build_prices, fetch_prices
from riftbound_card_db.collection import db
from riftbound_card_db.collection.key_cards import KeyCard, cheapest_by_name, key_cards
from riftbound_card_db.errors import PermissionDenied


def price(product: int, finish: str, market: float) -> dict[str, object]:
    return {"productId": product, "subTypeName": finish, "marketPrice": market,
            "lowPrice": market, "midPrice": market, "highPrice": market}


# c1 and c2 are two printings of one card; c3 is cheap but has a pricey foil;
# c4 sits exactly on the $10 line; c5 has no price at all; c6 is c1 spelt with a comma.
PRICES = {1: [
    price(1001, "Normal", 12.0), price(1001, "Foil", 30.0),
    price(1002, "Foil", 80.0),
    price(1003, "Normal", 0.25), price(1003, "Foil", 15.0),
    price(1004, "Normal", 10.0),
    price(1006, "Normal", 50.0),
]}


@pytest.fixture
def paths(tmp_path: Path) -> tuple[Path, Path]:
    """(catalog.db, prices.db) for the six cards above."""
    cards = [
        make_card(1, name="Jinx - Rebel"),
        make_card(2, name="Jinx - Rebel (Metal)"),
        make_card(3, name="Teemo"),
        make_card(4, name="Lux"),
        make_card(5, name="Garen"),
        make_card(6, name="Jinx, Rebel"),  # the VEN set's spelling of the same card
    ]
    catalog_db, prices_db = tmp_path / "catalog.db", tmp_path / "prices.db"
    build_db(validate_raw(write_raw(tmp_path / "raw", cards)), catalog_db)
    build_prices(fetch_prices(tmp_path / "raw_prices", fake_tcgcsv(PRICES)), prices_db)
    return catalog_db, prices_db


def test_cheapest_way_to_own_each_name(paths: tuple[Path, Path]) -> None:
    catalog_db, prices_db = paths
    # Garen has no price, so it's absent rather than $0; "Jinx, Rebel" is the same card as "Jinx - Rebel".
    assert cheapest_by_name(catalog_db, prices_db) == {"Jinx - Rebel": 12.0, "Teemo": 0.25, "Lux": 10.0}


def test_key_cards_group_printings_and_ignore_pricey_foils_of_cheap_cards(
    tmp_path: Path, paths: tuple[Path, Path]
) -> None:
    catalog_db, prices_db = paths
    con = db.connect(tmp_path / "collection.db")
    me = db.user_id(con, "me")
    db.add_cards(con, me, me, ["c1", "c1", "c4", "c5", "c6"], catalog_db)
    db.add_cards(con, me, me, ["c2", "c3"], catalog_db, finish="foil")
    assert key_cards(con, me, me, catalog_db, prices_db) == [
        KeyCard("Jinx - Rebel", 12.0, copies=4, card_ids=("c1", "c2", "c6")),
        KeyCard("Lux", 10.0, copies=1, card_ids=("c4",)),
    ]
    assert [k.name for k in key_cards(con, me, me, catalog_db, prices_db, threshold=11)] == ["Jinx - Rebel"]


def test_no_prices_means_no_key_cards(tmp_path: Path, paths: tuple[Path, Path]) -> None:
    catalog_db, _ = paths
    con = db.connect(tmp_path / "collection.db")
    me = db.user_id(con, "me")
    db.add_cards(con, me, me, ["c1"], catalog_db)
    assert key_cards(con, me, me, catalog_db, tmp_path / "missing.db") == []


def test_needs_permission(tmp_path: Path, paths: tuple[Path, Path]) -> None:
    catalog_db, prices_db = paths
    con = db.connect(tmp_path / "collection.db")
    me, alex = db.user_id(con, "me"), db.add_user(con, "alex")
    with pytest.raises(PermissionDenied):
        key_cards(con, alex, me, catalog_db, prices_db)
