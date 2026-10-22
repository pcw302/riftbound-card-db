"""Loading a whole collection for display (collection/owned.py), as the web page and the CLI do."""

from pathlib import Path

import pytest

from conftest import fake_tcgcsv, make_card, write_raw
from riftbound_card_db.catalog.build import build_db
from riftbound_card_db.catalog.checks import validate_raw
from riftbound_card_db.catalog.prices import build_prices, fetch_prices
from riftbound_card_db.collection import db
from riftbound_card_db.collection.owned import load_owned
from riftbound_card_db.errors import PermissionDenied


def test_copies_details_prices_value_and_missing(tmp_path: Path, small_catalog_db: Path) -> None:
    con = db.connect(tmp_path / "collection.db")
    me = db.user_id(con, "me")
    db.add_cards(con, me, me, ["c1", "c1", "c3"], small_catalog_db)
    db.add_cards(con, me, me, ["c1"], small_catalog_db, finish="foil")
    # A later catalog without c3 (the API removed it): c3 is still owned, but reported missing.
    later_catalog = tmp_path / "later.db"
    build_db(validate_raw(write_raw(tmp_path / "later_raw", [make_card(1), make_card(2)])), later_catalog)

    no_prices = load_owned(con, me, me, later_catalog, tmp_path / "prices.db")
    assert no_prices.finishes == {"c1": {"normal": 2, "foil": 1}, "c3": {"normal": 1}}
    assert no_prices.quantities == {"c1": 3, "c3": 1}
    assert set(no_prices.details) == {"c1"} and no_prices.missing == ["c3"]
    assert no_prices.prices_from is None and no_prices.value is None

    build_prices(fetch_prices(tmp_path / "raw_prices", fake_tcgcsv()), tmp_path / "prices.db")
    priced = load_owned(con, me, me, later_catalog, tmp_path / "prices.db")
    assert priced.value is not None
    assert priced.value.total == pytest.approx(2 * 0.25 + 3.5)  # c1: 2 normal + 1 foil
    assert priced.value.unpriced_copies == 1  # c3


def test_needs_permission(tmp_path: Path, small_catalog_db: Path) -> None:
    con = db.connect(tmp_path / "collection.db")
    me, alex = db.user_id(con, "me"), db.add_user(con, "alex")
    with pytest.raises(PermissionDenied):
        load_owned(con, alex, me, small_catalog_db, tmp_path / "prices.db")
