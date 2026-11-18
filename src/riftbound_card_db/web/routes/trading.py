from fastapi import APIRouter, Request
from fastapi.responses import Response, RedirectResponse

from riftbound_card_db.web.deps import State, SignedIn, Database, page, SameOrigin
from riftbound_card_db.collection import trading
from riftbound_card_db.catalog.lookup import card_details

router = APIRouter(prefix = '/trades')

@router.get('')
def trade_inbox(request: Request, st: State, user: SignedIn, con: Database) -> Response:
    trades = trading.list_trades(con, user.id)
    card_ids = [item.card_id for trade in trades for item in trade.items]
    cards = card_details(st.paths.catalog_db, card_ids)

    return page(request, 'trades.html', user, active = 'trades', trades = trades, cards = cards)

@router.post('/{trade_id}/accept', dependencies = [SameOrigin])
def accept(trade_id: int, user: SignedIn, con: Database):
    trading.accept_trade(con, trade_id, user.id)

    return RedirectResponse('/trades', status_code = 303)

@router.post('/{trade_id}/decline', dependencies = [SameOrigin])
def decline(trade_id: int, user: SignedIn, con: Database):
    trading.decline_trade(con, trade_id, user.id)

    return RedirectResponse('/trades', status_code = 303)