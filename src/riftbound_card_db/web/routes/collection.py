"""Collection pages (mine and other people's) and the card page with its copies stepper."""

import sqlite3
from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse, Response

from riftbound_card_db.catalog import browse
from riftbound_card_db.catalog.lookup import card_details
from riftbound_card_db.catalog.prices import card_prices, collection_value, price_info
from riftbound_card_db.collection import db
from riftbound_card_db.collection.owned import load_owned
from riftbound_card_db.errors import NotFound, PermissionDenied
from riftbound_card_db.paths import DataPaths
from riftbound_card_db.web import collection_view as view
from riftbound_card_db.web.deps import (
    SHARE_FIX,
    CollectionFilters,
    Database,
    SameOrigin,
    SignedIn,
    State,
    User,
    owner_access,
    page,
)
from riftbound_card_db.web.pictures import Pictures

router = APIRouter()


def collection_page(request: Request, paths: DataPaths, pictures: Pictures, user: User, con: sqlite3.Connection, owner: int,
                    owner_name: str, level: str, filters: view.Filters, added: int | None,
                    imported: int | None = None) -> Response:
    """My collection and someone else's share one page; `level` decides the edit controls."""
    owned = load_owned(con, user.id, owner, paths.catalog_db, paths.prices_db)
    tiles = view.make_tiles(owned.quantities, owned.details, pictures, owned.finishes, owned.prices)
    # The whole catalog's order is read only when it's used (about as slow as the Cards page),
    # and not for an empty collection, which doesn't need the catalog at all.
    set_order = browse.set_order(paths.catalog_db) if filters.sort == "set" and tiles else None
    shown = view.filter_tiles(tiles, filters, set_order)
    value = owned.value
    # With filters on, also what the cards shown are worth.
    shown_value = (collection_value({t.card.id: owned.finishes[t.card.id] for t in shown}, owned.prices)
                   if value and filters.active else None)
    mine = owner == user.id
    return page(
        request, "collection.html", user, active="collection" if mine else "shared",
        title="My collection" if mine else f"{owner_name}'s collection", mine=mine, owner_name=owner_name,
        level=level, tiles=shown, filters=filters, total_unique=len(tiles),
        shown_copies=sum(t.quantity for t in shown), missing=owned.missing,
        domains=view.DOMAINS, types=view.TYPES, sorts=view.SORTS, added=added, imported=imported,
        value=value, shown_value=shown_value, prices_from=owned.prices_from,
    )


@router.get("/collection")
def collection(
    request: Request,
    st: State,
    user: SignedIn,
    con: Database,
    filters: CollectionFilters,
    added: int | None = None,  # set by the review page after a scan is saved
    imported: int | None = None,  # set by the bulk-add preview: copies added from a list
) -> Response:
    return collection_page(request, st.paths, st.config.pictures, user, con, user.id, user.name, "edit", filters, added, imported)


@router.get("/u/{owner_name}")
def someones_collection(request: Request, owner_name: str, st: State, user: SignedIn, con: Database,
                        filters: CollectionFilters) -> Response:
    if owner_name == user.name:
        query = f"?{request.url.query}" if request.url.query else ""
        return RedirectResponse(f"/collection{query}", status_code=303)
    owner, level = owner_access(con, user, owner_name)
    return collection_page(request, st.paths, st.config.pictures, user, con, owner, owner_name, level, filters, None)


# --- One card, with the copies stepper ----------------------------------------------


def card_page_for(request: Request, paths: DataPaths, pictures: Pictures, user: User, con: sqlite3.Connection, owner: int,
                  owner_name: str, level: str, card_id: str, active: str, back: str, back_label: str) -> Response:
    """One card with the copies `owner` has of it, per finish. Shared by the collection's card
    page (/u/{owner}/cards/{id}) and the catalog's (/cards/{id}, always your own copies).
    Any catalog card can be shown, owned or not: at 0 copies the "+" adds the first one."""
    card = card_details(paths.catalog_db, [card_id]).get(card_id)
    facts = browse.card_facts(paths.catalog_db, card_id)
    if card is None or facts is None:
        raise NotFound(f"There is no card {card_id!r} in the catalog.", "Open the card from the Cards page.")
    owned = db.collection_finishes(con, user.id, owner).get(card_id, {})
    tile = view.make_tiles({card_id: sum(owned.values())}, {card_id: card}, pictures, grid=False)[0]
    price = card_prices(paths.prices_db, paths.catalog_db, [card_id]).get(card_id)
    # A basic rune is one entry on the Cards page for all its printings, so its page also
    # gives the copies of all of them (the steppers below change only this printing).
    printings = browse.rune_printings(paths.catalog_db, card)
    rune_total = None
    if printings:
        all_owned = db.collection(con, user.id, owner)
        rune_total = sum(all_owned.get(i, 0) for i in printings)
    # One copies stepper per finish the card is sold in, plus any finish already owned
    # (copies saved before finishes existed are 'normal', even for foil-only cards).
    sold = list(price.finishes) if price else list(db.FINISHES)
    finishes = [f for f in db.FINISHES if f in sold or f in owned]
    return page(request, "card.html", user, active=active, tile=tile, facts=facts,
                owner_name=owner_name, mine=owner == user.id, can_edit=level == "edit", owned=owned,
                total_owned=sum(owned.values()), finishes=finishes, rune_total=rune_total,
                rune_sets=len(printings),
                price=price, prices_from=price_info(paths.prices_db), back=back, back_label=back_label)


def change_copies_of(con: sqlite3.Connection, paths: DataPaths, user: User, owner: int, owner_name: str,
                     level: str, card_id: str, change: str, finish: str) -> None:
    """The card page's "+" / "−": one copy more or fewer, if the viewer may edit."""
    if level != "edit":
        raise PermissionDenied(f"{owner_name} has shared their collection with you to view, not to change.", SHARE_FIX)
    if change == "add":
        db.add_cards(con, user.id, owner, [card_id], paths.catalog_db, finish)  # checks the id and finish
    elif change == "remove":
        db.remove_card(con, user.id, owner, card_id, finish=finish)


@router.get("/u/{owner_name}/cards/{card_id}")
def card_page(request: Request, owner_name: str, card_id: str, st: State, user: SignedIn, con: Database) -> Response:
    owner, level = owner_access(con, user, owner_name)
    mine = owner == user.id
    return card_page_for(request, st.paths, st.config.pictures, user, con, owner, owner_name, level, card_id,
                         active="collection" if mine else "shared",
                         back="/collection" if mine else f"/u/{owner_name}",
                         back_label="My collection" if mine else f"{owner_name}'s collection")


@router.post("/u/{owner_name}/cards/{card_id}", dependencies=[SameOrigin])
def change_copies(owner_name: str, card_id: str, st: State, user: SignedIn, con: Database,
                  change: Annotated[str, Form()], finish: Annotated[str, Form()] = "normal") -> Response:
    owner, level = owner_access(con, user, owner_name)
    change_copies_of(con, st.paths, user, owner, owner_name, level, card_id, change, finish)
    # Back to the card even at 0 copies, so a mistaken "−" can be undone with "+".
    return RedirectResponse(f"/u/{owner_name}/cards/{card_id}", status_code=303)
