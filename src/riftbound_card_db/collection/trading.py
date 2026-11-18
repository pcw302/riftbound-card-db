import sqlite3 as sql

from riftbound_card_db.collection import db
from riftbound_card_db.errors import PipelineError, PermissionDenied, NotFound

from dataclasses import dataclass, field

def create_trade(con: sql.Connection, requester_id: int, recipient_id: int, offer: db.Copies, demand: db.Copies) -> int:
    '''
    Opens a trade request. Returns the trade requests's id as an integer.

    - requester_id: User ID of the initiator
    - recipient_id: User ID of the recipient
    - offer: The cards being send to the recipient
    - demand: The cards being recieved by the initiator
    '''

    # A user can offer or demand a card w/o anything in return
    if (not offer) and (not demand):
        raise PipelineError('You may not trade nothing!', 'Select at least one card to be traded.')

    with con:
        con.execute('BEGIN IMMEDIATE')
        if requester_id == recipient_id:
            raise PipelineError("You cannot trade with yourself.", "Choose another player.")

        db.require(db.can_view(con, requester_id, recipient_id), f"Request cards from {db.user_name(con, recipient_id)}'s collection.")

        for owner_id, copies in ((requester_id, offer), (recipient_id, demand)):
            for (card_id, finish), quantity in copies.items():
                if ((finish not in db.FINISHES) or (type(quantity) is not int) or (not 1 <= quantity <= 999_999_999_999_999_999)):
                    raise PipelineError("Invalid card quantity or finish.", "Choose a positive whole number of copies.")

        row = con.execute(
            """
            SELECT quantity FROM collection_entries
               WHERE user_id = ? AND card_id = ? AND finish = ?
            """, (owner_id, card_id, finish),
        ).fetchone()

        available = row[0] if row else 0
        if quantity > available:
            raise PipelineError(f"{db.user_name(con, owner_id)} has only " f"{available} {finish} copies of {card_id}.",
                "Reduce the quantity and try again.",
            )

        cursor = con.execute('INSERT INTO trade_requests (requester_id, recipient_id, created_at) VALUES (?, ?, ?)', (requester_id, recipient_id, db.now()))
        trade_id = cursor.lastrowid

        if trade_id is not None:
            con.executemany('INSERT INTO trade_request_items (trade_id, side, card_id, finish, quantity) VALUES (?, ?, ?, ?, ?)',
                            [
                               (trade_id, side, card_id, finish, quantity) 
                                for side, copies in (('offer', offer), ('demand', demand))
                                for (card_id, finish), quantity in copies.items()
                            ]
            )

            return trade_id

    raise ValueError('trade_id must be an integer, but is None.') # maybe need something more?

def accept_trade(con: sql.Connection, trade_id: int, actor_id: int) -> None:
    '''
    Accepts a proposed trade and transfers the cards in question.

    - trade_id: ID of the trade being considered (integer).
    - actor_id: User ID of the user accepting the trade (integer).
    '''

    with con:
        con.execute('BEGIN IMMEDIATE')

        trade = con.execute('SELECT requester_id, recipient_id, status FROM trade_requests WHERE id = ?', (trade_id,)).fetchone()

        if (trade is None) or (actor_id not in (trade[0], trade[1])):
            raise PipelineError('Trade requests not found.', 'Select a trade request from your inbox.')

        requester_id, recipient_id, status = trade
        if actor_id != recipient_id:
            raise PermissionDenied('Only the recipient may accept the trade!', "Wait for the recipient's response.")
        if status != 'pending':
            raise PipelineError('Trade already completed.', 'Refresh your trade requests.')

        lines = con.execute('SELECT side, card_id, finish, quantity FROM trade_request_items WHERE trade_id = ?', (trade_id,)).fetchall()

        offered = {}
        demanded = {}

        for side, card_id, finish, quantity in lines:
            copies = offered if side == 'offer' else demanded
            copies[card_id, finish] = quantity

        stamp = db.now()
        for owner_id, copies in ((requester_id, offered), (recipient_id, demanded)):
            for (card_id, finish), quantity in copies.items():

                key = (owner_id, card_id, finish)
                row = con.execute('SELECT quantity FROM collection_entries WHERE user_id = ? AND card_id = ? AND finish = ?', key).fetchone()

                if (row is None) or (row[0] < quantity):
                    raise PipelineError('A user no longer has enough copies to complete the trade.', 'Start a new trade.')

                remaining = row[0] - quantity
                if remaining == 0:
                    con.execute('DELETE FROM collection_entries WHERE user_id = ? AND card_id = ? AND finish = ?', key)

                else:
                    con.execute('UPDATE collection_entries SET quantity = ?, updated_at = ? WHERE user_id = ? AND card_id = ? AND finish = ?', (remaining, stamp, *key))

        db._add_copies_sql(con, recipient_id, offered)
        db._add_copies_sql(con, requester_id, demanded)
        con.execute("UPDATE trade_requests SET status = 'accepted', resolved_at = ? WHERE id = ?", (stamp, trade_id))

def decline_trade(con: sql.Connection, trade_id: int, actor_id: int) -> None:
    '''
    Declines a trade request,

    - trade_id: ID of the trade.
    - actor_id: User ID of the user denying the trade.
    '''

    with con:
        cursor = con.execute("UPDATE trade_requests SET status = 'declined', resolved_at = ? WHERE id = ? AND recipient_id = ? AND status = 'pending'",
                             (db.now(), trade_id, actor_id))

        if cursor.rowcount != 1:
            raise NotFound('No pending trade found.', 'Refresh your trade requests.')

@dataclass(frozen = True)
class TradeItem:
    side: str
    card_id: str
    finish: str
    quantity: int

@dataclass
class TradeRequest:
    id: int

    requester_name: str
    recipient_name: str

    incoming: bool
    status: str
    created_at: str
    resolved_at: str | None

    items: list[TradeItem] = field(default_factory = list)

def list_trades(con: sql.Connection, user_id: int) -> list[TradeRequest]:
    '''
    Returns the player's incoming and outgoing trades as a list.

    - user_id: User ID of the user to be evaluated.
    '''

    rows = con.execute(
        '''
        SELECT t.id, requester.name, recipient.name, t.recipient_id,
        t.status, t.created_at, t.resolved_at,
        i.side, i.card_id, i.finish, i.quantity
        FROM trade_requests AS t
        JOIN users AS requester ON requester.id = t.requester_id
        JOIN users AS recipient ON recipient.id = t.recipient_id
        JOIN trade_request_items AS i ON i.trade_id = t.id
        WHERE t.requester_id = ? OR t.recipient_id = ?
        ORDER BY t.id DESC, i.side, i.card_id, i.finish
        ''', (user_id, user_id)
    )

    trades: dict[int, TradeRequest] = {}

    for row in rows:
        (trade_id, requester_name, recipient_name, recipient_id, status, created_at, resolved_at, side, card_id, finish, quantity) = row

        if trade_id not in trades:
            trades[trade_id] = TradeRequest(trade_id, requester_name, recipient_name, recipient_id == user_id, status, created_at, resolved_at)
        
        trades[trade_id].items.append(TradeItem(side, card_id, finish, quantity))

    return list(trades.values())