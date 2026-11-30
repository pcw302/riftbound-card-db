"""Reading card details from the catalog (catalog/lookup.py)."""

import threading
from pathlib import Path

import pytest

from conftest import make_card, write_raw
from riftbound_card_db.catalog.build import build_db
from riftbound_card_db.catalog.checks import validate_raw
from conftest import BASE_SET
from riftbound_card_db.catalog import lookup
from riftbound_card_db.catalog.lookup import all_sets, card_details, cards_in_set, open_catalog, placeholders, search_by_name
from riftbound_card_db.errors import PipelineError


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


def test_catalog_reads_take_turns_and_always_give_the_lock_back(small_catalog_db: Path) -> None:
    """open_catalog holds lookup.READ_LOCK until close() (see READ_LOCK for why)."""
    first = open_catalog(small_catalog_db)
    inner = open_catalog(small_catalog_db)  # the same thread may open it again: no deadlock
    inner.close()
    opened_elsewhere = threading.Event()

    def other_thread() -> None:
        open_catalog(small_catalog_db).close()
        opened_elsewhere.set()

    thread = threading.Thread(target=other_thread)
    thread.start()
    assert not opened_elsewhere.wait(0.2)  # waits while this thread's read is open
    first.close()
    first.close()  # closing twice gives the lock back only once
    assert opened_elsewhere.wait(5)
    thread.join()
    with pytest.raises(PipelineError):
        open_catalog(small_catalog_db.parent / "missing.db")  # refused before taking the lock
    free: list[bool] = []

    def try_lock() -> None:  # from another thread: this one could re-enter a lock it still held
        free.append(lookup.READ_LOCK.acquire(blocking=False))
        if free[0]:
            lookup.READ_LOCK.release()

    checker = threading.Thread(target=try_lock)
    checker.start()
    checker.join()
    assert free == [True]  # nothing still holds it
