"""What the deck builder needs from catalog.db: every card as a rules.DeckCard.

The whole catalog is read once (about 1,600 rows, ~20 ms) and kept in memory until
catalog.db changes, like the Cards page's list (browse._ALL_CARDS): the builder looks cards
up on every + / −, and dictionary lookups are much quicker than a query each time.
"""

from dataclasses import dataclass, field, replace
from pathlib import Path

from riftbound_card_db.catalog import browse
from riftbound_card_db.catalog.lookup import open_catalog
from riftbound_card_db.catalog.match import PROMO_PREFIXES
from riftbound_card_db.collection.key_cards import deck_names
from riftbound_card_db.decks.rules import DeckCard, champion_part


@dataclass(frozen=True)
class DeckCatalog:
    cards: dict[str, DeckCard]  # {card id: DeckCard}, every card in the catalog
    champion_names: frozenset[str]  # champion_part() of every Champion unit (rules.check_deck)
    riftbound_ids: dict[str, str] = field(default_factory=dict)  # {card id: "ven-084a-166"}, for deck codes
    ordinary: dict[str, str] = field(default_factory=dict)  # {card id: the printing one_per_name shows for its name}

    def ordinary_printing(self, card_id: str) -> str:
        """The printing the builder shows for this card's name. Imports save this one, so a
        promo or alternate art in a pasted deck becomes the card the builder would have added."""
        return self.ordinary.get(card_id, card_id)


# {(path, modification time, size): DeckCatalog}; only the newest is kept.
_LOADED: dict[tuple[str, int, int], DeckCatalog] = {}


def load_deck_catalog(catalog_db: Path) -> DeckCatalog:
    """Every card as a DeckCard. A missing catalog raises open_catalog's PipelineError."""
    key = (str(catalog_db), *_stat(catalog_db))
    if key not in _LOADED:
        _LOADED.clear()
        _LOADED[key] = _read(catalog_db)
    return _LOADED[key]


def _stat(path: Path) -> tuple[int, int]:
    try:
        stat = path.stat()
    except OSError:
        return (0, 0)  # no file: _read raises the usual "run update" error
    return (stat.st_mtime_ns, stat.st_size)


def _read(catalog_db: Path) -> DeckCatalog:
    names = deck_names(catalog_db)
    con = open_catalog(catalog_db)
    try:
        rows = con.execute("SELECT id, type, supertype, energy, power FROM cards").fetchall()
        riftbound_ids = dict(con.execute("SELECT id, riftbound_id FROM cards"))
        domains: dict[str, list[str]] = {}
        for card_id, domain in con.execute("SELECT card_id, domain FROM card_domains ORDER BY card_id, domain"):
            domains.setdefault(card_id, []).append(domain)
        tags: dict[str, list[str]] = {}
        for card_id, tag in con.execute("SELECT card_id, tag FROM card_tags ORDER BY card_id, tag"):
            tags.setdefault(card_id, []).append(tag)
    finally:
        con.close()
    cards = {
        card_id: DeckCard(card_id, names[card_id], card_type, supertype,
                          tuple(domains.get(card_id, ())), tuple(tags.get(card_id, ())), energy, power)
        for card_id, card_type, supertype, energy, power in rows
    }
    champions = frozenset(champion_part(c.name) for c in cards.values()
                          if c.type == "Unit" and c.supertype == "Champion")
    catalog = DeckCatalog(cards, champions, riftbound_ids)
    shown = {cards[c.card.id].name: c.card.id
             for c in one_per_name(browse.find_cards(catalog_db, browse.CatalogFilters()), catalog)}
    ordinary = {card_id: shown[card.name] for card_id, card in cards.items() if card.name in shown}
    return replace(catalog, ordinary=ordinary)


def one_per_name(found: list[browse.CatalogCard], catalog: DeckCatalog) -> list[browse.CatalogCard]:
    """One entry per decklist name, for the builder's search and the Legend picker: a deck
    needs "3 Jinx, Rebel", not a choice of five printings. The entry kept is the most
    ordinary printing (printing_rank), and the newest of those (the Cards page's order)."""
    chosen: dict[str, browse.CatalogCard] = {}
    for c in found:
        deck_card = catalog.cards.get(c.card.id)
        if deck_card is None:
            continue
        current = chosen.get(deck_card.name)
        if current is None or printing_rank(c) < printing_rank(current):
            chosen[deck_card.name] = c
    keep = {c.card.id for c in chosen.values()}
    return [c for c in found if c.card.id in keep]  # in the original order


def search(catalog_db: Path, catalog: DeckCatalog, filters: browse.CatalogFilters) -> list[browse.CatalogCard]:
    """The builder's search: every name with a printing that matches, shown as its ordinary
    printing. Printings of one card can have different tags (only the overnumbered Vayne -
    Hunter is tagged Sentinel), so the match alone could show a special printing."""
    matched = {catalog.cards[c.card.id].name for c in browse.find_cards(catalog_db, filters) if c.card.id in catalog.cards}
    everything = one_per_name(browse.find_cards(catalog_db, browse.CatalogFilters()), catalog)
    return [c for c in everything if catalog.cards[c.card.id].name in matched]


def printing_rank(c: browse.CatalogCard) -> int:
    """0 for an ordinary printing, 1 for one from a promo set, 2 for a special printing
    (alternate art, Metal …). Promos look like the ordinary card but can cost far more: the
    judge promo of Heimerdinger - Inventor is $388, the ordinary card $0.27."""
    if c.section == browse.SECTIONS[1]:
        return 2
    return 1 if c.card.set_id.lower() in PROMO_PREFIXES else 0


def basic_runes(catalog_db: Path) -> dict[str, str]:
    """{domain: card id} of each domain's basic rune, the printing the Cards page shows (the
    newest ordinary one), for the rune deck (summary.split_runes, runes_by_power)."""
    found = browse.find_cards(catalog_db, browse.CatalogFilters(type="Rune"))
    runes: dict[str, str] = {}
    for c in found:
        if c.section == browse.SECTIONS[2] and len(c.card.domains) == 1:  # the merged basic runes
            runes.setdefault(c.card.domains[0], c.card.id)
    return runes
