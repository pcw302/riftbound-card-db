"""Key cards: the expensive cards a user owns, so top decks can be recommended from them.

Competitive decks revolve around a few cards worth over $10; the rest of a deck is cheap
commons. What stops people building a deck is those few, so the deck recommender (planned)
will suggest decks whose key cards the user already has.

Two choices, both so the answer means "can play this card", which is what a decklist asks:

- **By name, not printing.** A decklist says "Jinx - Rebel", and any printing of it is legal
  ("Jinx - Rebel (Metal)" counts too), so printings are grouped by catalog.match.printed_name.
  Names are compared as letters only (catalog.match.normalise), because the VEN set writes
  "Rengar, Trophy Hunter" where the other sets write "Rengar - Trophy Hunter" for the same card.
- **The cheapest way to own it.** A name is a key card when even its cheapest printing and
  finish costs at least KEY_CARD_PRICE. A $0.25 common whose foil sells for $15 is not
  what stops anyone building a deck.

Nothing is stored: prices change daily and so do collections, so a saved list would go
stale. It's worked out when asked, from the collection (with its permission check) and prices.db.
"""

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from riftbound_card_db.catalog.lookup import open_catalog
from riftbound_card_db.catalog.match import normalise, printed_name
from riftbound_card_db.catalog.prices import card_prices
from riftbound_card_db.collection import db

KEY_CARD_PRICE = 10.00  # US dollars, TCGplayer market price; "worth more than $10" (inclusive)


@dataclass(frozen=True)
class KeyCard:
    name: str  # the name a decklist uses, without a "(Metal)"-style printing tag
    cheapest: float  # the cheapest market price over every printing and finish of the name
    copies: int  # copies the user owns, over every printing and finish
    card_ids: tuple[str, ...]  # which printings they own, sorted


def deck_names(catalog_db: Path) -> dict[str, str]:
    """{card_id: the name a decklist uses} for every card. Printings and spellings of one card
    get the same name: the alphabetically first spelling, which is the " - " one most sets use."""
    con = open_catalog(catalog_db)
    try:
        printed = {card_id: printed_name(name) for card_id, name in con.execute("SELECT id, name FROM cards")}
    finally:
        con.close()
    spelling: dict[str, str] = {}  # {letters-only name: chosen spelling}
    for name in printed.values():
        key = normalise(name)
        spelling[key] = min(name, spelling.get(key, name))
    return {card_id: spelling[normalise(name)] for card_id, name in printed.items()}


def cheapest_by_name(catalog_db: Path, prices_db: Path, names: dict[str, str] | None = None) -> dict[str, float]:
    """{deck name: cheapest market price} over the whole catalog. A name with no price
    (no TCGplayer id, or no recent sales) is absent: unknown, never $0."""
    names = deck_names(catalog_db) if names is None else names
    cheapest: dict[str, float] = {}
    for card_id, card in card_prices(prices_db, catalog_db, list(names)).items():
        for finish in card.finishes.values():
            if finish.market is not None:
                name = names[card_id]
                cheapest[name] = min(finish.market, cheapest.get(name, finish.market))
    return cheapest


def key_cards(
    con: sqlite3.Connection,
    viewer_id: int,
    owner_id: int,
    catalog_db: Path,
    prices_db: Path,
    threshold: float = KEY_CARD_PRICE,
) -> list[KeyCard]:
    """The key cards in owner's collection, most expensive first. No prices.db gives []."""
    owned = db.collection(con, viewer_id, owner_id)  # checks the viewer may see it
    if not owned:
        return []
    names = deck_names(catalog_db)
    cheapest = cheapest_by_name(catalog_db, prices_db, names)
    by_name: dict[str, list[str]] = {}
    for card_id in owned:
        if card_id in names:  # a card a catalog update removed has no name or price
            by_name.setdefault(names[card_id], []).append(card_id)
    found = [
        KeyCard(name, cheapest[name], sum(owned[i] for i in ids), tuple(sorted(ids)))
        for name, ids in by_name.items()
        if cheapest.get(name, 0.0) >= threshold
    ]
    return sorted(found, key=lambda k: (-k.cheapest, k.name))
