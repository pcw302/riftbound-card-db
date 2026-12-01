"""What a deck needs from your collection, and what the missing cards cost.

Decisions (docs/deck-builder-plan.md, section 3):

- **By name.** A deck needs "3 Jinx - Rebel"; any printing is legal, so a Metal copy counts as
  owned. Copies are added up over every section (main deck, sideboard, champion …).
- **The viewer's own collection**, also on someone else's deck: "could *I* build this?".
- **Cheapest way to finish:** each missing copy is priced at the cheapest market price over
  every printing and finish of its name (key_cards.cheapest_by_name). Missing copies with no
  price are counted separately, never added as $0.

The energy curve and the type and domain counts are here too: everything the deck panel
shows besides the cards themselves.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from riftbound_card_db.collection.key_cards import cheapest_by_name
from riftbound_card_db.decks.cards import DeckCatalog
from riftbound_card_db.decks.rules import COLORLESS, RUNE_COUNT, DeckList

CURVE_TOP = 7  # the energy curve's last bar is "7+"


@dataclass(frozen=True)
class NameRow:
    name: str
    needed: int  # copies the deck uses, over every section
    owned: int  # copies the viewer owns, over every printing and finish
    price: float | None  # the cheapest copy, or None when no printing has a price

    @property
    def missing(self) -> int:
        return max(self.needed - self.owned, 0)

    @property
    def missing_cost(self) -> float | None:
        return None if self.price is None else self.missing * self.price


@dataclass(frozen=True)
class DeckSummary:
    rows: dict[str, NameRow]  # {decklist name: NameRow}
    needed: int  # copies in the deck
    missing: int  # copies the viewer doesn't own
    missing_cost: float  # US dollars, for the missing copies that have a price
    unpriced_missing: int  # missing copies with no price (not in missing_cost)

    @property
    def have(self) -> int:
        return self.needed - self.missing


def owned_by_name(owned: Mapping[str, int], catalog: DeckCatalog) -> dict[str, int]:
    """{decklist name: copies} from {card id: copies} (db.collection)."""
    by_name: dict[str, int] = {}
    for card_id, copies in owned.items():
        card = catalog.cards.get(card_id)
        if card is not None:  # a card a catalog update removed has no name
            by_name[card.name] = by_name.get(card.name, 0) + copies
    return by_name


def needed_by_name(deck: DeckList, catalog: DeckCatalog) -> dict[str, int]:
    needed: dict[str, int] = {}
    for rows in deck.values():
        for card_id, copies in rows.items():
            card = catalog.cards.get(card_id)
            if card is not None:
                needed[card.name] = needed.get(card.name, 0) + copies
    return needed


def cheapest_prices(catalog_db: Path, prices_db: Path, catalog: DeckCatalog, names: set[str]) -> dict[str, float]:
    """{name: cheapest market price} for these names only (asking for every printing of them,
    not the whole catalog, keeps a deck page quick)."""
    printings = {card_id: card.name for card_id, card in catalog.cards.items() if card.name in names}
    return cheapest_by_name(catalog_db, prices_db, printings) if printings else {}


def summarise(deck: DeckList, catalog: DeckCatalog, owned: Mapping[str, int], cheapest: Mapping[str, float]) -> DeckSummary:
    """Needed / owned / missing per name and the totals. `owned` is {card id: copies} of the
    viewer's collection; `cheapest` is cheapest_prices()."""
    have = owned_by_name(owned, catalog)
    rows = {name: NameRow(name, needed, have.get(name, 0), cheapest.get(name))
            for name, needed in needed_by_name(deck, catalog).items()}
    cost = sum(row.missing_cost or 0.0 for row in rows.values())
    unpriced = sum(row.missing for row in rows.values() if row.price is None)
    return DeckSummary(rows, sum(r.needed for r in rows.values()), sum(r.missing for r in rows.values()),
                       round(cost, 2), unpriced)


@dataclass(frozen=True)
class DeckStats:
    curve: list[tuple[str, int]]  # [("0", copies), ... ("7+", copies)], main deck + champion
    types: dict[str, int]  # {"Unit": 22, "Spell": 14, ...}, main deck + champion
    domains: dict[str, int]  # copies per domain; a two-domain card counts in both

    @property
    def tallest(self) -> int:
        return max((n for _, n in self.curve), default=0)


def deck_stats(deck: DeckList, catalog: DeckCatalog) -> DeckStats:
    curve = [0] * (CURVE_TOP + 1)
    types: dict[str, int] = {}
    domains: dict[str, int] = {}
    for section in ("champion", "main"):
        for card_id, copies in deck.get(section, {}).items():
            card = catalog.cards.get(card_id)
            if card is None:
                continue
            if card.energy is not None:
                curve[min(card.energy, CURVE_TOP)] += copies
            types[card.type] = types.get(card.type, 0) + copies
            for domain in card.domains:
                if domain != COLORLESS:
                    domains[domain] = domains.get(domain, 0) + copies
    labels = [str(n) for n in range(CURVE_TOP)] + [f"{CURVE_TOP}+"]
    return DeckStats(list(zip(labels, curve)), types, dict(sorted(domains.items())))


def split_runes(domains: tuple[str, ...], rune_ids: Mapping[str, str]) -> dict[str, int]:
    """An even rune deck for the Legend's domains (the Deckbuilding Primer's 6 / 6 start):
    {rune card id: copies}, 12 in all. rune_ids is {domain: its basic rune's card id}."""
    usable = [d for d in domains if d in rune_ids]
    if not usable:
        return {}
    share, extra = divmod(RUNE_COUNT, len(usable))
    return {rune_ids[d]: share + (1 if n < extra else 0) for n, d in enumerate(usable)}
