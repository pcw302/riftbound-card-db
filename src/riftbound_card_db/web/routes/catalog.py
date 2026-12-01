"""The Cards page: browse and filter every card in the catalog (`catalog/browse.py`), and the
catalog's card page, which shows how many copies of the card you own."""

from typing import Annotated
from urllib.parse import parse_qsl, urlencode

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse, Response

from riftbound_card_db.catalog import browse
from riftbound_card_db.catalog.lookup import all_sets
from riftbound_card_db.catalog.prices import card_prices, price_info
from riftbound_card_db.collection import db
from riftbound_card_db.web import collection_view as view
from riftbound_card_db.web.deps import Database, SameOrigin, SignedIn, State, page
from riftbound_card_db.web.routes.collection import card_page_for, change_copies_of

router = APIRouter()

# The same colours as the rarity diamond on the card page (card.html).
RARITY_COLOURS = {"Common": "var(--text-muted)", "Uncommon": "var(--calm)", "Rare": "var(--mind)",
                  "Epic": "var(--chaos)", "Showcase": "var(--order)", "Promo": "var(--fury)"}


@router.get("/cards")
def catalog(request: Request, st: State, user: SignedIn, con: Database) -> Response:
    paths = st.paths
    query = request.query_params
    filters = browse.CatalogFilters.from_query({key: query.getlist(key) for key in query.keys()})
    owned = db.collection_finishes(con, user.id, user.id)  # your own collection: the permission check passes
    cards = browse.keep_owned(browse.find_cards(paths.catalog_db, filters), set(owned), filters.owned)
    # Prices for every matching card, because sorting by price needs them all, not just one page's.
    prices = card_prices(paths.prices_db, paths.catalog_db, [c.card.id for c in cards])
    shown = browse.page_of(browse.sort_cards(cards, filters.sort, prices), filters.page)

    def tiles_of(page_cards: list[browse.CatalogCard]) -> list[view.Tile]:
        # A merged rune shows the copies of all its printings (CatalogCard.printings).
        tiles = []
        for c in page_cards:
            image = view.image_if_downloaded(c.card, paths.images)
            tiles.append(view.Tile(c.card, sum(sum(owned.get(i, {}).values()) for i in c.ids), image,
                                   foil=sum(owned.get(i, {}).get("foil", 0) for i in c.ids),
                                   price=browse.price_of(prices.get(c.card.id)),
                                   thumb=view.thumb_if_made(image, paths.thumbs)))
        return tiles

    sets = all_sets(paths.catalog_db)
    # The query string without `page`, for the Previous / Next links (which the infinite scroll
    # follows) and for each card's link back (so "← All cards" returns to the same filtered list).
    kept = [(k, v) for k, v in query.multi_items() if k != "page"]
    return page(
        request, "catalog.html", user, active="cards", filters=filters, tiles=tiles_of(shown.cards), page_info=shown,
        total=len(cards), owned_shown=sum(1 for c in cards if any(i in owned for i in c.ids)),
        query_without_page=urlencode(kept),
        sets=sets, tags=browse.all_tags(paths.catalog_db), domains=browse.DOMAINS,
        rarities=browse.RARITIES, rarity_colours=RARITY_COLOURS, types=browse.TYPES,
        supertypes=browse.SUPERTYPES, stats=browse.STATS, owned_choices=browse.OWNED_CHOICES,
        sorts=browse.SORTS, prices_from=price_info(paths.prices_db),
    )


def back_to_list(back: str) -> str:
    """The filtered Cards page a card was opened from. `back` is that page's query string; it
    is parsed and encoded again and only ever put after "/cards?", so a crafted link can't
    send anyone to another page or site."""
    query = urlencode(parse_qsl(back))
    return "/cards" + (f"?{query}" if query else "")


@router.get("/cards/{card_id}")
def catalog_card(request: Request, card_id: str, st: State, user: SignedIn, con: Database,
                 back: str = "") -> Response:
    return card_page_for(request, st.paths, user, con, user.id, user.name, "edit", card_id,
                         active="cards", back=back_to_list(back), back_label="All cards")


@router.post("/cards/{card_id}", dependencies=[SameOrigin])
def catalog_change_copies(card_id: str, st: State, user: SignedIn, con: Database,
                          change: Annotated[str, Form()], finish: Annotated[str, Form()] = "normal",
                          back: str = "") -> Response:
    """The "+" / "−" on the catalog's card page: always your own collection."""
    change_copies_of(con, st.paths, user, user.id, user.name, "edit", card_id, change, finish)
    suffix = f"?{urlencode({'back': back})}" if back else ""
    return RedirectResponse(f"/cards/{card_id}{suffix}", status_code=303)
