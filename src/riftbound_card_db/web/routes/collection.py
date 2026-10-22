"""Collection pages (mine and other people's) and the card page with its copies stepper."""

import sqlite3
from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse, Response

from riftbound_card_db.catalog.lookup import card_details, card_domains
from riftbound_card_db.catalog.prices import card_prices, collection_value, price_info
from riftbound_card_db.collection import db
from riftbound_card_db.errors import NotFound, PermissionDenied
from riftbound_card_db.paths import DataPaths
from riftbound_card_db.web import collection_view as view
from riftbound_card_db.web.deps import (
    SHARE_FIX,
    CollectionFilters,
    Database,
    SignedIn,
    State,
    User,
    owner_access,
    page,
)

router = APIRouter()


def collection_page(request: Request, paths: DataPaths, user: User, con: sqlite3.Connection, owner: int,
                    owner_name: str, level: str, filters: view.Filters, added: int | None) -> Response:
    """My collection and someone else's share one page; `level` decides the edit controls."""
    finishes = db.collection_finishes(con, user.id, owner)
    quantities = {card_id: sum(by_finish.values()) for card_id, by_finish in finishes.items()}
    ids = list(quantities)
    details = card_details(paths.catalog_db, ids)
    prices = card_prices(paths.prices_db, paths.catalog_db, ids)
    tiles = view.make_tiles(quantities, details, card_domains(paths.catalog_db, ids), paths.images, finishes, prices)
    shown = view.filter_tiles(tiles, filters)
    prices_from = price_info(paths.prices_db)
    value = collection_value(finishes, prices) if prices_from else None
    # With filters on, also what the cards shown are worth.
    shown_value = collection_value({t.card.id: finishes[t.card.id] for t in shown}, prices) if value and filters.active else None
    mine = owner == user.id
    return page(
        request, "collection.html", user, active="collection" if mine else "shared",
        title="My collection" if mine else f"{owner_name}'s collection", mine=mine, owner_name=owner_name,
        level=level, tiles=shown, filters=filters, total_unique=len(tiles),
        shown_copies=sum(t.quantity for t in shown), missing=view.missing_ids(quantities, details),
        domains=view.DOMAINS, types=view.TYPES, sorts=view.SORTS, added=added,
        value=value, shown_value=shown_value, prices_from=prices_from,
    )


@router.get("/collection")
def collection(
    request: Request,
    st: State,
    user: SignedIn,
    con: Database,
    filters: CollectionFilters,
    added: int | None = None,  # set by the review page after a scan is saved
) -> Response:
    return collection_page(request, st.paths, user, con, user.id, user.name, "edit", filters, added)


@router.get("/u/{owner_name}")
def someones_collection(request: Request, owner_name: str, st: State, user: SignedIn, con: Database,
                        filters: CollectionFilters) -> Response:
    if owner_name == user.name:
        query = f"?{request.url.query}" if request.url.query else ""
        return RedirectResponse(f"/collection{query}", status_code=303)
    owner, level = owner_access(con, user, owner_name)
    return collection_page(request, st.paths, user, con, owner, owner_name, level, filters, None)


# --- One card, with the copies stepper ----------------------------------------------


@router.get("/u/{owner_name}/cards/{card_id}")
def card_page(request: Request, owner_name: str, card_id: str, st: State, user: SignedIn, con: Database) -> Response:
    paths = st.paths
    owner, level = owner_access(con, user, owner_name)
    card = card_details(paths.catalog_db, [card_id]).get(card_id)
    if card is None:
        raise NotFound(f"There is no card {card_id!r} in the catalog.", "Open the card from a collection page.")
    owned = db.collection_finishes(con, user.id, owner).get(card_id, {})
    tile = view.make_tiles({card_id: sum(owned.values())}, {card_id: card},
                           card_domains(paths.catalog_db, [card_id]), paths.images)[0]
    price = card_prices(paths.prices_db, paths.catalog_db, [card_id]).get(card_id)
    # One copies stepper per finish the card is sold in, plus any finish already owned
    # (copies saved before finishes existed are 'normal', even for foil-only cards).
    sold = list(price.finishes) if price else list(db.FINISHES)
    finishes = [f for f in db.FINISHES if f in sold or f in owned]
    mine = owner == user.id
    return page(request, "card.html", user, active="collection" if mine else "shared", tile=tile,
                owner_name=owner_name, mine=mine, can_edit=level == "edit", owned=owned, finishes=finishes,
                price=price, prices_from=price_info(paths.prices_db),
                back="/collection" if mine else f"/u/{owner_name}")


@router.post("/u/{owner_name}/cards/{card_id}")
def change_copies(owner_name: str, card_id: str, st: State, user: SignedIn, con: Database,
                  change: Annotated[str, Form()], finish: Annotated[str, Form()] = "normal") -> Response:
    owner, level = owner_access(con, user, owner_name)
    if level != "edit":
        raise PermissionDenied(f"{owner_name} has shared their collection with you to view, not to change.", SHARE_FIX)
    if change == "add":
        db.add_cards(con, user.id, owner, [card_id], st.paths.catalog_db, finish)  # checks the id and finish
    elif change == "remove":
        db.remove_card(con, user.id, owner, card_id, finish=finish)
    # Back to the card even at 0 copies, so a mistaken "−" can be undone with "+".
    return RedirectResponse(f"/u/{owner_name}/cards/{card_id}", status_code=303)
