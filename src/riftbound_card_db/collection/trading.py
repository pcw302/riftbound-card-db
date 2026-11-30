"""Trade requests between players: propose, accept, decline or cancel.

A trade lists the copies the requester gives ('offer') and the copies they ask for
('demand'). Nothing moves until the recipient accepts; then both sides move in one
transaction, or not at all. Collections are only read and changed through `db`'s
helpers (`_require_copies_sql`, `_take_copies_sql`, `_add_copies_sql`), never here.
"""

import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from riftbound_card_db.collection import db
from riftbound_card_db.collection.bulk import MAX_COPIES
from riftbound_card_db.errors import NotFound, PermissionDenied, PipelineError

NO_TRADE_FIX = "Refresh your trades page and pick a trade from it."


def create_trade(
    con: sqlite3.Connection,
    requester_id: int,
    recipient_id: int,
    offer: db.Copies,
    demand: db.Copies,
    catalog_db: Path,
) -> int:
    """Open a trade request and return its id.

    - offer: copies the requester gives the recipient.
    - demand: copies the requester asks for from the recipient.
    One side may be empty (a gift, or a request for a gift), but not both.
    """
    if requester_id == recipient_id:
        raise PipelineError("You cannot trade with yourself.", "Choose another player.")
    if not offer and not demand:
        raise PipelineError("This trade has no cards in it.", "Choose at least one card to give or to receive.")
    # You can only ask for cards you can see, so trading needs the recipient's view share.
    db.require(db.can_view(con, requester_id, recipient_id), f"trade with {db.user_name(con, recipient_id)}")
    for copies in (offer, demand):
        db.check_copies(copies, catalog_db)  # finishes, quantity >= 1, card ids in the catalog
        if any(quantity > MAX_COPIES for quantity in copies.values()):
            raise PipelineError(f"A trade can move at most {MAX_COPIES} copies of a card.",
                                f"Use a number from 1 to {MAX_COPIES}.")

    with con:
        # IMMEDIATE takes the write lock now, so the copies can't change between the
        # check and the insert.
        con.execute("BEGIN IMMEDIATE")
        db._require_copies_sql(con, requester_id, offer, "Offer only copies you have.")
        db._require_copies_sql(con, recipient_id, demand, "Ask only for copies they have.")
        cursor = con.execute(
            "INSERT INTO trade_requests (requester_id, recipient_id, created_at) VALUES (?, ?, ?)",
            (requester_id, recipient_id, db.now()),
        )
        trade_id = cursor.lastrowid
        assert trade_id is not None  # always set after an INSERT
        con.executemany(
            "INSERT INTO trade_request_items (trade_id, side, card_id, finish, quantity) VALUES (?, ?, ?, ?, ?)",
            [
                (trade_id, side, card_id, finish, quantity)
                for side, copies in (("offer", offer), ("demand", demand))
                for (card_id, finish), quantity in copies.items()
            ],
        )
    return trade_id


def _trade_parties(con: sqlite3.Connection, trade_id: int, actor_id: int) -> tuple[int, int, str]:
    """(requester_id, recipient_id, status) of a trade actor takes part in.

    A trade between two other players gets the same NotFound as no trade at all, so nobody
    can find out which trade numbers exist.
    """
    row = con.execute(
        "SELECT requester_id, recipient_id, status FROM trade_requests WHERE id = ?", (trade_id,)
    ).fetchone()
    if row is None or actor_id not in (row[0], row[1]):
        raise NotFound(f"There is no trade {trade_id}.", NO_TRADE_FIX)
    return row[0], row[1], row[2]


def accept_trade(con: sqlite3.Connection, trade_id: int, actor_id: int) -> None:
    """The recipient accepts: both sides' copies move, all or nothing.

    Each player's copies are checked again, because they may have been removed or traded
    away since the trade was proposed.
    """
    with con:
        con.execute("BEGIN IMMEDIATE")
        requester_id, recipient_id, status = _trade_parties(con, trade_id, actor_id)
        if actor_id != recipient_id:
            raise PermissionDenied("Only the player a trade was sent to can accept it.",
                                   "Wait for their answer, or cancel the trade.")
        if status != "pending":
            raise PipelineError(f"Trade {trade_id} was already {status}.", NO_TRADE_FIX)

        offered: dict[tuple[str, str], int] = {}
        demanded: dict[tuple[str, str], int] = {}
        items = con.execute(
            "SELECT side, card_id, finish, quantity FROM trade_request_items WHERE trade_id = ?", (trade_id,)
        )
        for side, card_id, finish, quantity in items.fetchall():
            (offered if side == "offer" else demanded)[card_id, finish] = quantity

        fix = "Decline this trade and ask for a new one."
        db._require_copies_sql(con, requester_id, offered, fix)
        db._require_copies_sql(con, recipient_id, demanded, fix)
        db._take_copies_sql(con, requester_id, offered)
        db._take_copies_sql(con, recipient_id, demanded)
        db._add_copies_sql(con, recipient_id, offered)
        db._add_copies_sql(con, requester_id, demanded)
        con.execute(
            "UPDATE trade_requests SET status = 'accepted', resolved_at = ? WHERE id = ?", (db.now(), trade_id)
        )


def decline_trade(con: sqlite3.Connection, trade_id: int, actor_id: int) -> None:
    """The recipient declines a pending trade. It stays in both players' history."""
    with con:
        cursor = con.execute(
            "UPDATE trade_requests SET status = 'declined', resolved_at = ? "
            "WHERE id = ? AND recipient_id = ? AND status = 'pending'",
            (db.now(), trade_id, actor_id),
        )
        if cursor.rowcount != 1:
            raise NotFound(f"There is no pending trade {trade_id} sent to you.", NO_TRADE_FIX)


def cancel_trade(con: sqlite3.Connection, trade_id: int, actor_id: int) -> None:
    """The requester withdraws a pending trade.

    It is deleted rather than given a 'cancelled' status: nothing moved and the recipient
    never answered, so there is nothing worth keeping (and the status list in SCHEMA_V7
    can't change without rebuilding the table).
    """
    with con:
        con.execute("BEGIN IMMEDIATE")
        requester_id, _, status = _trade_parties(con, trade_id, actor_id)
        if actor_id != requester_id or status != "pending":
            raise NotFound(f"There is no pending trade {trade_id} sent by you.", NO_TRADE_FIX)
        con.execute("DELETE FROM trade_request_items WHERE trade_id = ?", (trade_id,))
        con.execute("DELETE FROM trade_requests WHERE id = ?", (trade_id,))


@dataclass(frozen=True)
class TradeItem:
    side: str  # 'offer' (requester gives) or 'demand' (requester receives)
    card_id: str
    finish: str
    quantity: int


@dataclass
class TradeRequest:
    id: int
    requester_name: str
    recipient_name: str
    incoming: bool  # True when the user asked about is the recipient
    status: str
    created_at: str
    resolved_at: str | None
    items: list[TradeItem] = field(default_factory=list)


def list_trades(con: sqlite3.Connection, user_id: int) -> list[TradeRequest]:
    """The user's incoming and outgoing trades, newest first."""
    rows = con.execute(
        """
        SELECT t.id, requester.name, recipient.name, t.recipient_id,
               t.status, t.created_at, t.resolved_at,
               i.side, i.card_id, i.finish, i.quantity
        FROM trade_requests AS t
        JOIN users AS requester ON requester.id = t.requester_id
        JOIN users AS recipient ON recipient.id = t.recipient_id
        JOIN trade_request_items AS i ON i.trade_id = t.id
        WHERE t.requester_id = ? OR t.recipient_id = ?
        ORDER BY t.id DESC, i.side, i.card_id, i.finish
        """,
        (user_id, user_id),
    )
    trades: dict[int, TradeRequest] = {}
    for (trade_id, requester_name, recipient_name, recipient_id, status, created_at, resolved_at,
         side, card_id, finish, quantity) in rows:
        if trade_id not in trades:
            trades[trade_id] = TradeRequest(trade_id, requester_name, recipient_name, recipient_id == user_id,
                                            status, created_at, resolved_at)
        trades[trade_id].items.append(TradeItem(side, card_id, finish, quantity))
    return list(trades.values())
