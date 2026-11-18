import re

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response

from riftbound_card_db.catalog.lookup import card_details
from riftbound_card_db.collection import db, trading
from riftbound_card_db.errors import NotFound, PermissionDenied, PipelineError
from riftbound_card_db.web.deps import (Database, SameOrigin, SignedIn, State, owner_access, page)

router = APIRouter(prefix="/trades")

def render_inbox(request, st, user, con, *, error=None, status_code=200):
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


def render_composer(request, recipient_name, st, user, con, *, values = None, error = None, status_code = 200):
    recipient_id, _ = owner_access(con, user, recipient_name)
    if recipient_id == user.id: raise PipelineError("You cannot trade with yourself.", "Choose another player.")

    inventories = (
        ("offer", "You give", db.collection_finishes(con, user.id, user.id)),
        ("demand", "You receive",
         db.collection_finishes(con, user.id, recipient_id)),
    )

    cards = card_details(
        st.paths.catalog_db,
        list({
            card_id
            for _, _, inventory in inventories
            for card_id in inventory
        }),
    )

    sections = []
    for side, label, inventory in inventories:
        rows = [
            (cards[card_id], finish, quantity)
            for card_id, finishes in inventory.items()
            if card_id in cards
            for finish, quantity in finishes.items()
            if quantity > 0
        ]
        rows.sort(key=lambda row: (
            row[0].name.casefold(), row[0].id, row[1]
        ))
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
def trade_inbox(
    request: Request, st: State, user: SignedIn, con: Database
) -> Response:
    return render_inbox(request, st, user, con)

@router.get("/new/{recipient_name}")
def new_trade(
    request: Request, recipient_name: str,
    st: State, user: SignedIn, con: Database,
) -> Response:
    return render_composer(request, recipient_name, st, user, con)

@router.post("/new/{recipient_name}", dependencies=[SameOrigin])
async def submit_trade(
    request: Request, recipient_name: str,
    st: State, user: SignedIn, con: Database,
) -> Response:
    recipient_id, _ = owner_access(con, user, recipient_name)
    values = {}
    sides = {"offer": {}, "demand": {}}

    try:
        async with request.form() as form:
            submitted = list(form.multi_items())

        seen = set()
        for key, value in submitted:
            if key in seen or not isinstance(value, str): raise PipelineError("Invalid card selection.", "Reload and try again.")
            
            seen.add(key)
            values[key] = value

            parts = key.split(":", 2)
            if (
                len(parts) != 3
                or parts[0] not in sides
                or parts[1] not in db.FINISHES
                or not parts[2]
            ): raise PipelineError("Invalid card selection.", "Reload and try again.")

            if value == "": continue
            if re.fullmatch(r"[0-9]{1,18}", value) is None:
                raise PipelineError("Quantities must be whole numbers.",  "Enter zero or more copies.")

            side, finish, card_id = parts
            quantity = int(value)

            if quantity: sides[side][card_id, finish] = quantity

        for copies in sides.values():
            db.check_card_ids(st.paths.catalog_db, [card_id for card_id, _ in copies])

        trading.create_trade(con, user.id, recipient_id, sides["offer"], sides["demand"])

    except (PermissionDenied, NotFound): raise

    except PipelineError as exc:
        return render_composer(
            request, recipient_name, st, user, con,
            values=values,
            error=f"{exc.message} {exc.fix}",
            status_code=400,
        )

    return RedirectResponse("/trades?sent=1", status_code=303)

def resolve_trade(request, st, user, con, trade_id, operation):
    try:
        operation(con, trade_id, user.id)
    except (PermissionDenied, NotFound):
        raise

    except PipelineError as exc:
        return render_inbox(
            request, st, user, con,
            error=f"{exc.message} {exc.fix}",
            status_code=400,
        )
    
    return RedirectResponse("/trades", status_code=303)

@router.post("/{trade_id}/accept", dependencies=[SameOrigin])
def accept(
    request: Request, trade_id: int,
    st: State, user: SignedIn, con: Database,
) -> Response:
    return resolve_trade(request, st, user, con, trade_id, trading.accept_trade)

@router.post("/{trade_id}/decline", dependencies=[SameOrigin])
def decline(request: Request, trade_id: int, st: State, user: SignedIn, con: Database) -> Response:
    return resolve_trade(request, st, user, con, trade_id, trading.decline_trade)