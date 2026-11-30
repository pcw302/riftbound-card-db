"""Trades: the inbox (`/trades`), building a trade (`/trades/new/{name}`) and answering one.

Endpoint names start with `trade_` because `url_for` looks them up by name across every
router, so a plain `accept` could clash with another page's.
"""

import re
import sqlite3
from collections.abc import Callable

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response

from riftbound_card_db.catalog.lookup import card_details
from riftbound_card_db.collection import db, trading
from riftbound_card_db.errors import NotFound, PermissionDenied, PipelineError
from riftbound_card_db.web.deps import AppState, Database, SameOrigin, SignedIn, State, User, owner_access, page

router = APIRouter(prefix="/trades")

# A quantity box holds digits only; the size limit itself is create_trade's (MAX_COPIES).
# Six digits is just short enough that int() never sees a huge number.
QUANTITY = re.compile(r"[0-9]{1,6}")
BAD_FORM = PipelineError("Invalid card selection.", "Reload the page and try again.")


def render_inbox(
    request: Request, st: AppState, user: User, con: sqlite3.Connection,
    *, error: str | None = None, status_code: int = 200,
) -> Response:
    trades = trading.list_trades(con, user.id)
    cards = card_details(st.paths.catalog_db, list({item.card_id for trade in trades for item in trade.items}))
    return page(
        request, "trades.html", user,
        status_code=status_code,
        active="trades",
        trades=trades,
        cards=cards,
        players=db.shared_with(con, user.id),
        error=error,
        sent=request.query_params.get("sent") == "1",
    )


def render_composer(
    request: Request, recipient_name: str, st: AppState, user: User, con: sqlite3.Connection,
    *, values: dict[str, str] | None = None, error: str | None = None, status_code: int = 200,
) -> Response:
    recipient_id, _ = owner_access(con, user, recipient_name)
    if recipient_id == user.id:
        raise PipelineError("You cannot trade with yourself.", "Choose another player.")

    inventories = (
        ("offer", "You give", db.collection_finishes(con, user.id, user.id)),
        ("demand", "You receive", db.collection_finishes(con, user.id, recipient_id)),
    )
    cards = card_details(st.paths.catalog_db, list({card_id for _, _, inventory in inventories for card_id in inventory}))

    sections = []
    for side, label, inventory in inventories:
        rows = [
            (cards[card_id], finish, quantity)
            for card_id, finishes in inventory.items()
            if card_id in cards
            for finish, quantity in finishes.items()
            if quantity > 0
        ]
        rows.sort(key=lambda row: (row[0].name.casefold(), row[0].id, row[1]))
        sections.append((side, label, rows))

    return page(
        request, "trade_new.html", user,
        status_code=status_code,
        active="trades",
        recipient_name=recipient_name,
        sections=sections,
        values=values or {},
        error=error,
    )


@router.get("")
def trade_inbox(request: Request, st: State, user: SignedIn, con: Database) -> Response:
    return render_inbox(request, st, user, con)


@router.get("/new/{recipient_name}")
def trade_new(request: Request, recipient_name: str, st: State, user: SignedIn, con: Database) -> Response:
    return render_composer(request, recipient_name, st, user, con)


@router.post("/new/{recipient_name}", dependencies=[SameOrigin])
async def trade_submit(request: Request, recipient_name: str, st: State, user: SignedIn, con: Database) -> Response:
    recipient_id, _ = owner_access(con, user, recipient_name)
    values: dict[str, str] = {}  # what was typed, to fill the form again after a mistake
    sides: dict[str, dict[tuple[str, str], int]] = {"offer": {}, "demand": {}}

    try:
        async with request.form() as form:
            submitted = list(form.multi_items())

        for key, value in submitted:
            # Each box is named side:finish:card_id; a repeated or uploaded field is not ours.
            if key in values or not isinstance(value, str):
                raise BAD_FORM
            values[key] = value
            parts = key.split(":", 2)
            if len(parts) != 3 or parts[0] not in sides or parts[1] not in db.FINISHES or not parts[2]:
                raise BAD_FORM
            if value == "":
                continue
            if QUANTITY.fullmatch(value) is None:
                raise PipelineError("Quantities must be whole numbers.", "Enter zero or more copies.")
            side, finish, card_id = parts
            if int(value):
                sides[side][card_id, finish] = int(value)

        trading.create_trade(con, user.id, recipient_id, sides["offer"], sides["demand"], st.paths.catalog_db)

    except (PermissionDenied, NotFound):
        raise  # answered by the 403 / 404 error pages
    except PipelineError as exc:
        return render_composer(
            request, recipient_name, st, user, con, values=values, error=f"{exc.message} {exc.fix}", status_code=400
        )

    return RedirectResponse("/trades?sent=1", status_code=303)


def resolve_trade(
    request: Request, st: AppState, user: User, con: sqlite3.Connection, trade_id: int,
    operation: Callable[[sqlite3.Connection, int, int], None],
) -> Response:
    try:
        operation(con, trade_id, user.id)
    except (PermissionDenied, NotFound):
        raise
    except PipelineError as exc:
        return render_inbox(request, st, user, con, error=f"{exc.message} {exc.fix}", status_code=400)
    return RedirectResponse("/trades", status_code=303)


@router.post("/{trade_id}/accept", dependencies=[SameOrigin])
def trade_accept(request: Request, trade_id: int, st: State, user: SignedIn, con: Database) -> Response:
    return resolve_trade(request, st, user, con, trade_id, trading.accept_trade)


@router.post("/{trade_id}/decline", dependencies=[SameOrigin])
def trade_decline(request: Request, trade_id: int, st: State, user: SignedIn, con: Database) -> Response:
    return resolve_trade(request, st, user, con, trade_id, trading.decline_trade)


@router.post("/{trade_id}/cancel", dependencies=[SameOrigin])
def trade_cancel(request: Request, trade_id: int, st: State, user: SignedIn, con: Database) -> Response:
    return resolve_trade(request, st, user, con, trade_id, trading.cancel_trade)
