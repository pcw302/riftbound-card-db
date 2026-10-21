"""What the collection page shows: one tile per card, filtered and sorted.

Kept apart from the routes as plain functions, so the filtering can be tested without
a web server. The filters arrive as GET query values (`?q=pup&domain=Fury&sort=qty`),
which keeps a filtered view bookmarkable.
"""

from dataclasses import dataclass
from pathlib import Path

from riftbound_card_db.catalog.images import image_file_name
from riftbound_card_db.catalog.lookup import CardInfo

# Same order as the mockup's chips. The names match catalog/models.py ALLOWED_DOMAINS.
DOMAINS = ["Fury", "Calm", "Mind", "Body", "Chaos", "Order", "Colorless"]
TYPES = ["Unit", "Spell", "Gear", "Rune", "Legend", "Battlefield"]
SORTS = {"name": "name", "set": "set & number", "rarity": "rarity", "qty": "quantity"}
# Lowest to highest; sorting by rarity shows the rarest first.
RARITY_ORDER = ["Common", "Uncommon", "Rare", "Epic", "Showcase", "Promo"]


@dataclass(frozen=True)
class Tile:
    card: CardInfo
    domains: list[str]
    quantity: int
    image: str | None  # file name in data/images/, or None if it isn't downloaded

    @property
    def code(self) -> str:
        return f"{self.card.set_id} · {self.card.collector_number:03d}"


@dataclass(frozen=True)
class Filters:
    text: str = ""
    domains: frozenset[str] = frozenset()
    type: str = ""
    sort: str = "name"

    @classmethod
    def from_query(cls, text: str | None, domains: list[str], type: str | None, sort: str | None) -> "Filters":
        """Unknown values are dropped rather than refused: a stale bookmark or an edited
        link then still shows the collection, just less filtered."""
        return cls(
            text=(text or "").strip(),
            domains=frozenset(d for d in domains if d in DOMAINS),
            type=type if type in TYPES else "",
            sort=sort if sort in SORTS else "name",
        )

    @property
    def active(self) -> bool:
        return bool(self.text or self.domains or self.type)


def make_tiles(
    quantities: dict[str, int], details: dict[str, CardInfo], domains: dict[str, list[str]], images_dir: Path
) -> list[Tile]:
    """One tile per owned card that is still in the catalog (see `missing_ids` for the rest)."""
    tiles = []
    for card_id, quantity in quantities.items():
        card = details.get(card_id)
        if card is None:
            continue
        image = image_file_name(card.image_url)
        tiles.append(Tile(card, domains.get(card_id, []), quantity, image if (images_dir / image).is_file() else None))
    return tiles


def missing_ids(quantities: dict[str, int], details: dict[str, CardInfo]) -> list[str]:
    """Owned card ids that a catalog update removed: shown as a warning, never hidden silently."""
    return sorted(card_id for card_id in quantities if card_id not in details)


def matches(tile: Tile, filters: Filters) -> bool:
    return (
        filters.text.lower() in tile.card.name.lower()
        and (not filters.type or tile.card.type == filters.type)
        # A two-domain card shows up under either of its domains.
        and (not filters.domains or not filters.domains.isdisjoint(tile.domains))
    )


def sort_key(tile: Tile, sort: str) -> tuple[object, ...]:
    card = tile.card
    by_name = (card.name.lower(), card.set_id, card.collector_number)
    if sort == "set":
        return (card.set_id, card.collector_number)
    if sort == "rarity":
        rank = RARITY_ORDER.index(card.rarity) if card.rarity in RARITY_ORDER else -1
        return (-rank, *by_name)
    if sort == "qty":
        return (-tile.quantity, *by_name)
    return by_name


def filter_tiles(tiles: list[Tile], filters: Filters) -> list[Tile]:
    return sorted((t for t in tiles if matches(t, filters)), key=lambda t: sort_key(t, filters.sort))
