"""What the deck pages show, worked out once per request and handed to the templates.

The routes (routes/decks.py) only read the form and call collection/decks.py; everything a
deck page displays (sections with pictures, owned / missing, legality, cost, curve) is put
together here, so the view page, the builder and the deck list all show the same numbers.
"""

import sqlite3
from dataclasses import dataclass
from riftbound_card_db.catalog.lookup import CardInfo, card_details
from riftbound_card_db.collection import db
from riftbound_card_db.collection.decks import SavedDeck
from riftbound_card_db.decks.banned import BanList, load_banned
from riftbound_card_db.decks.cards import DeckCatalog, basic_runes, load_deck_catalog
from riftbound_card_db.decks.rules import (
    BATTLEFIELD_COUNT, EXTRA_LEGEND_COUNT, MAIN_DECK_SIZE, MAX_SIDEBOARD, RUNE_COUNT, SECTION_LABELS, SECTIONS,
    DeckCard, Problem, check_deck, count, has_neeko, is_banned,
)
from riftbound_card_db.decks.summary import DeckStats, DeckSummary, NameRow, cheapest_prices, deck_stats, summarise
from riftbound_card_db.paths import DataPaths
from riftbound_card_db.web.pictures import Pictures

# What each section's counter shows: "38/39". The rules' 40 cards are the Chosen Champion, who has
# a section of their own, and 39 others.
TARGETS = {"legend": 1, "extra_legend": EXTRA_LEGEND_COUNT, "champion": 1, "main": MAIN_DECK_SIZE - 1,
           "battlefield": BATTLEFIELD_COUNT, "rune": RUNE_COUNT, "sideboard": MAX_SIDEBOARD}


@dataclass(frozen=True)
class DeckRow:
    """One printing in one section of the deck."""
    card: CardInfo
    deck_card: DeckCard
    quantity: int
    owned: NameRow | None  # owned / missing for the card's name, over the whole deck; None for a rune
    banned: bool
    picture: str | None  # Pictures.grid()


@dataclass(frozen=True)
class DeckSection:
    key: str  # one of SECTIONS
    label: str
    rows: list[DeckRow]
    count: int  # copies in the section
    target: int  # TARGETS
    problems: list[Problem]  # except wrong card counts, which the counter shows

    @property
    def counter(self) -> str:
        return f"{self.count}/{self.target}"

    @property
    def complete(self) -> bool:
        """Is the number of cards right? A sideboard may have fewer than its 10."""
        return self.count == self.target or (self.key == "sideboard" and self.count < self.target)


@dataclass(frozen=True)
class DeckPage:
    deck: SavedDeck
    catalog: DeckCatalog
    sections: list[DeckSection]
    problems: list[Problem]
    summary: DeckSummary
    stats: DeckStats
    legend: DeckRow | None
    ban_list: BanList
    spare_runes: list[DeckRow]  # the Legend's runes the deck has none of: the builder lists them at 0, with a +
    neeko: bool  # Neeko, Blending In is in the deck: it needs extra Legends

    @property
    def legal(self) -> bool:
        return not self.problems

    @property
    def main_full(self) -> bool:
        main = self.section("main")
        return main is not None and main.count >= main.target

    def section(self, key: str) -> DeckSection | None:
        return next((s for s in self.sections if s.key == key), None)


def deck_page(paths: DataPaths, pictures: Pictures, con: sqlite3.Connection, viewer_id: int, deck: SavedDeck,
              ban_list: BanList | None = None, catalog: DeckCatalog | None = None) -> DeckPage:
    """Everything a deck page shows; ownership is the viewer's own collection."""
    catalog = catalog or load_deck_catalog(paths.catalog_db)
    ban_list = ban_list or load_banned()
    problems = check_deck(deck.cards, catalog.cards, catalog.champion_names, ban_list.names)
    owned = db.collection(con, viewer_id, viewer_id)  # your own collection: always allowed
    names = {catalog.cards[i].name for i in deck.card_ids() if i in catalog.cards}
    summary = summarise(deck.cards, catalog, owned, cheapest_prices(paths.catalog_db, paths.prices_db, catalog, names))
    infos = card_details(paths.catalog_db, deck.card_ids())

    neeko = has_neeko(deck.cards, catalog.cards)
    sections = []
    for key in SECTIONS:
        if key == "extra_legend" and not neeko and not deck.cards.get(key):
            continue  # only a Neeko deck has extra Legends (shown if left over, so they can be removed)
        rows = []
        for card_id, quantity in deck.cards.get(key, {}).items():
            info, deck_card = infos.get(card_id), catalog.cards.get(card_id)
            if info is None or deck_card is None:
                continue  # removed from the catalog: check_deck reports it
            rows.append(DeckRow(info, deck_card, quantity, summary.rows.get(deck_card.name),
                                is_banned(deck_card, ban_list.names), pictures.grid(info)))
        rows.sort(key=lambda r: (r.deck_card.energy if r.deck_card.energy is not None else 99, r.card.name.casefold()))
        sections.append(DeckSection(key, SECTION_LABELS[key], rows, count(deck.cards, key), TARGETS[key],
                                    [p for p in problems if p.section == key and not p.counted]))
    legend_rows = sections[0].rows
    wanted = [rune for domain, rune in basic_runes(paths.catalog_db).items()
              if len(legend_rows) == 1 and domain in legend_rows[0].deck_card.domains
              and not any(domain in catalog.cards[i].domains for i in deck.cards.get("rune", {}) if i in catalog.cards)]
    rune_infos = card_details(paths.catalog_db, wanted) if wanted else {}
    spare_runes = [DeckRow(info, catalog.cards[i], 0, None, False, pictures.grid(info)) for i, info in rune_infos.items()]
    return DeckPage(deck, catalog, sections, problems, summary, deck_stats(deck.cards, catalog),
                    legend_rows[0] if len(legend_rows) == 1 else None, ban_list, spare_runes, neeko)


@dataclass(frozen=True)
class DeckListing:
    """A line in the deck list: the deck, its Legend's picture, legality and your cost."""
    deck: SavedDeck
    legend: CardInfo | None
    legend_picture: str | None  # Pictures.grid()
    legal: bool
    summary: DeckSummary


def deck_listings(paths: DataPaths, pictures: Pictures, con: sqlite3.Connection, viewer_id: int, decks: list[SavedDeck]) -> list[DeckListing]:
    """Listings for many decks with one catalog, ban list, collection and price read."""
    if not decks:
        return []
    catalog = load_deck_catalog(paths.catalog_db)
    ban_list = load_banned()
    owned = db.collection(con, viewer_id, viewer_id)
    all_ids = sorted({i for deck in decks for i in deck.card_ids()})
    names = {catalog.cards[i].name for i in all_ids if i in catalog.cards}
    cheapest = cheapest_prices(paths.catalog_db, paths.prices_db, catalog, names)
    legend_ids = [next(iter(d.cards["legend"])) for d in decks if d.cards.get("legend")]
    infos = card_details(paths.catalog_db, legend_ids)
    listings = []
    for deck in decks:
        legend_id = next(iter(deck.cards.get("legend", {})), None)
        legend = infos.get(legend_id) if legend_id else None
        legal = not check_deck(deck.cards, catalog.cards, catalog.champion_names, ban_list.names)
        listings.append(DeckListing(deck, legend, pictures.grid(legend) if legend else None, legal,
                                    summarise(deck.cards, catalog, owned, cheapest)))
    return listings
