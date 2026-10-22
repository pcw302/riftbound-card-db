"""Everything shown about a whole collection, loaded in one place: the copies, the cards'
details, their prices and what the collection is worth.

The web collection page and the CLI `collection` command both show this, so they load it
the same way. Reading the copies goes through db.collection_finishes, so the viewer must
be allowed to see the owner's collection.
"""

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from riftbound_card_db.catalog.lookup import CardInfo, card_details
from riftbound_card_db.catalog.prices import CardPrice, CollectionValue, PriceInfo, card_prices, collection_value, price_info
from riftbound_card_db.collection import db


@dataclass(frozen=True)
class OwnedCollection:
    finishes: dict[str, dict[str, int]]  # {card_id: {finish: copies}}
    quantities: dict[str, int]  # {card_id: copies in every finish}
    details: dict[str, CardInfo]  # only the owned cards still in the catalog
    prices: dict[str, CardPrice]  # only the owned cards with a price
    prices_from: PriceInfo | None  # when the prices are from; None = never downloaded
    value: CollectionValue | None  # None when there are no prices at all
    # Owned card ids that a catalog update removed: shown as a warning, never hidden silently.
    missing: list[str]


def load_owned(con: sqlite3.Connection, viewer_id: int, owner_id: int, catalog_db: Path, prices_db: Path) -> OwnedCollection:
    finishes = db.collection_finishes(con, viewer_id, owner_id)  # checks the viewer may see it
    quantities = {card_id: sum(by_finish.values()) for card_id, by_finish in finishes.items()}
    ids = list(quantities)
    details = card_details(catalog_db, ids)
    prices = card_prices(prices_db, catalog_db, ids)
    prices_from = price_info(prices_db)
    return OwnedCollection(
        finishes=finishes,
        quantities=quantities,
        details=details,
        prices=prices,
        prices_from=prices_from,
        value=collection_value(finishes, prices) if prices_from else None,
        missing=sorted(card_id for card_id in quantities if card_id not in details),
    )
