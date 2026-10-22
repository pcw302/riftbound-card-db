"""Reading card details from the catalog (catalog/lookup.py)."""

from pathlib import Path

from conftest import make_card, write_raw
from riftbound_card_db.catalog.build import build_db
from riftbound_card_db.catalog.checks import validate_raw
from riftbound_card_db.catalog.lookup import card_details, placeholders, search_by_name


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
