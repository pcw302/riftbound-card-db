"""Trades between players (collection/trading.py): proposing, accepting, declining, cancelling."""

import sqlite3
from pathlib import Path

import pytest

from riftbound_card_db.collection import db, trading
from riftbound_card_db.errors import NotFound, PermissionDenied, PipelineError


@pytest.fixture
def con(tmp_path: Path) -> sqlite3.Connection:
    """me owns 2 normal c1; bob owns 1 normal c2 and 1 foil c3; bob shares (view) with me."""
    con = db.connect(tmp_path / "collection.db")
    me, bob = db.user_id(con, "me"), db.add_user(con, "bob")
    db.share(con, bob, me, "view")
    with con:
        db._add_copies_sql(con, me, {("c1", "normal"): 2})
        db._add_copies_sql(con, bob, {("c2", "normal"): 1, ("c3", "foil"): 1})
    return con


def ids(con: sqlite3.Connection) -> tuple[int, int]:
    return db.user_id(con, "me"), db.user_id(con, "bob")


def owned(con: sqlite3.Connection, name: str) -> dict[str, dict[str, int]]:
    uid = db.user_id(con, name)
    return db.collection_finishes(con, uid, uid)


def test_a_swap_moves_both_sides_on_accept(con: sqlite3.Connection, small_catalog_db: Path) -> None:
    me, bob = ids(con)
    trade = trading.create_trade(con, me, bob, {("c1", "normal"): 1}, {("c3", "foil"): 1}, small_catalog_db)
    assert owned(con, "me") == {"c1": {"normal": 2}}  # nothing moves before the answer

    trading.accept_trade(con, trade, bob)
    assert owned(con, "me") == {"c1": {"normal": 1}, "c3": {"foil": 1}}
    assert owned(con, "bob") == {"c1": {"normal": 1}, "c2": {"normal": 1}}  # bob's c3 row is gone at 0
    [listed] = trading.list_trades(con, me)
    assert listed.status == "accepted" and not listed.incoming and listed.resolved_at is not None


def test_a_gift_needs_nothing_in_return(con: sqlite3.Connection, small_catalog_db: Path) -> None:
    # This used to be refused: the copies check ran once, after its loops, on the wrong player.
    me, bob = ids(con)
    trade = trading.create_trade(con, me, bob, {("c1", "normal"): 2}, {}, small_catalog_db)
    trading.accept_trade(con, trade, bob)
    assert owned(con, "me") == {}
    assert owned(con, "bob")["c1"] == {"normal": 2}


def test_every_card_is_checked_not_just_the_last(con: sqlite3.Connection, small_catalog_db: Path) -> None:
    # This used to be accepted: only the last demanded card was checked.
    me, bob = ids(con)
    with pytest.raises(PipelineError, match="me has only 2 normal copies of c1, not 50"):
        trading.create_trade(con, me, bob, {("c1", "normal"): 50}, {("c2", "normal"): 1}, small_catalog_db)
    with pytest.raises(PipelineError, match="bob has only 0 normal copies of c3"):
        trading.create_trade(con, me, bob, {}, {("c2", "normal"): 1, ("c3", "normal"): 1}, small_catalog_db)
    assert trading.list_trades(con, me) == []


@pytest.mark.parametrize(
    ("offer", "message"),
    [
        ({}, "no cards"),
        ({("c1", "shiny"): 1}, "Unknown finish"),
        ({("c1", "normal"): 0}, "Can't add 0"),
        ({("c1", "normal"): 1000}, "at most 999"),
        ({("nope", "normal"): 1}, "not in the card catalog"),
    ],
)
def test_bad_trades_are_refused(
    con: sqlite3.Connection, small_catalog_db: Path, offer: dict[tuple[str, str], int], message: str
) -> None:
    me, bob = ids(con)
    with pytest.raises(PipelineError, match=message):
        trading.create_trade(con, me, bob, offer, {}, small_catalog_db)


def test_trading_needs_a_view_share_and_another_player(con: sqlite3.Connection, small_catalog_db: Path) -> None:
    me, bob = ids(con)
    with pytest.raises(PermissionDenied):
        trading.create_trade(con, bob, me, {("c2", "normal"): 1}, {}, small_catalog_db)  # me never shared
    with pytest.raises(PipelineError, match="yourself"):
        trading.create_trade(con, me, me, {("c1", "normal"): 1}, {}, small_catalog_db)


def test_only_the_recipient_answers(con: sqlite3.Connection, small_catalog_db: Path) -> None:
    me, bob = ids(con)
    eve = db.add_user(con, "eve")
    trade = trading.create_trade(con, me, bob, {("c1", "normal"): 1}, {}, small_catalog_db)
    with pytest.raises(PermissionDenied):
        trading.accept_trade(con, trade, me)
    with pytest.raises(NotFound):
        trading.accept_trade(con, trade, eve)  # same answer as a trade that doesn't exist
    with pytest.raises(NotFound):
        trading.accept_trade(con, 999, bob)
    with pytest.raises(NotFound):
        trading.decline_trade(con, trade, me)

    trading.decline_trade(con, trade, bob)
    with pytest.raises(PipelineError, match="already declined"):
        trading.accept_trade(con, trade, bob)
    assert owned(con, "me") == {"c1": {"normal": 2}}


def test_accepting_checks_the_copies_again(con: sqlite3.Connection, small_catalog_db: Path) -> None:
    me, bob = ids(con)
    trade = trading.create_trade(con, me, bob, {("c1", "normal"): 2}, {("c2", "normal"): 1}, small_catalog_db)
    db.remove_card(con, me, me, "c1")  # me now has only 1
    with pytest.raises(PipelineError, match="me has only 1 normal copy of c1"):
        trading.accept_trade(con, trade, bob)
    # All or nothing: bob's side didn't move either, and the trade is still pending.
    assert owned(con, "bob") == {"c2": {"normal": 1}, "c3": {"foil": 1}}
    assert trading.list_trades(con, me)[0].status == "pending"


def test_the_requester_can_cancel_a_pending_trade(con: sqlite3.Connection, small_catalog_db: Path) -> None:
    me, bob = ids(con)
    trade = trading.create_trade(con, me, bob, {("c1", "normal"): 1}, {}, small_catalog_db)
    with pytest.raises(NotFound):
        trading.cancel_trade(con, trade, bob)  # the recipient declines instead
    trading.cancel_trade(con, trade, me)
    assert trading.list_trades(con, me) == trading.list_trades(con, bob) == []
    assert con.execute("SELECT COUNT(*) FROM trade_request_items").fetchone()[0] == 0

    done = trading.create_trade(con, me, bob, {("c1", "normal"): 1}, {}, small_catalog_db)
    trading.accept_trade(con, done, bob)
    with pytest.raises(NotFound):
        trading.cancel_trade(con, done, me)  # an answered trade stays in the history


def test_deleting_a_user_deletes_their_trades(con: sqlite3.Connection, small_catalog_db: Path) -> None:
    me, bob = ids(con)
    trading.create_trade(con, me, bob, {("c1", "normal"): 1}, {}, small_catalog_db)
    db.delete_user(con, "bob")
    assert trading.list_trades(con, me) == []
    assert con.execute("SELECT COUNT(*) FROM trade_request_items").fetchone()[0] == 0
