"""What the collection page shows: one tile per card, filtered and sorted.

Kept apart from the routes as plain functions, so the filtering can be tested without
a web server. The filters arrive as GET query values (`?q=pup&domain=Fury&sort=qty`),
which keeps a filtered view bookmarkable.
"""

from dataclasses import dataclass
from pathlib import Path

from riftbound_card_db.catalog.images import image_file_name, thumb_folder
from riftbound_card_db.catalog.lookup import CardInfo
from riftbound_card_db.catalog.prices import CardPrice

# Same order as the mockup's chips. The names match catalog/models.py ALLOWED_DOMAINS.
DOMAINS = ["Fury", "Calm", "Mind", "Body", "Chaos", "Order", "Colorless"]
TYPES = ["Unit", "Spell", "Gear", "Rune", "Legend", "Battlefield"]
# "set" (the default) is the Cards page's order: newest set first, special printings after
# each set's cards, then runes and battlefields (catalog/browse.py set_order).
SORTS = {"set": "set, newest first", "name": "name", "rarity": "rarity", "qty": "quantity", "price": "price"}
# Lowest to highest; sorting by rarity shows the rarest first.
RARITY_ORDER = ["Common", "Uncommon", "Rare", "Epic", "Showcase", "Promo"]


@dataclass(frozen=True)
class Tile:
    card: CardInfo  # card.domains gives the strip colours and the domain filter
    quantity: int
    image: str | None  # file name in data/images/, or None if it isn't downloaded
    foil: int = 0  # how many of the copies are foil
    price: float | None = None  # market price of one copy (the dearest finish owned); None = no price
    # The small copy for grids (catalog/images.py make_thumbnails), or None to show the image
    # itself (the card page, or a data folder where `update` hasn't made thumbnails yet).
    thumb: str | None = None

    @property
    def code(self) -> str:
        return f"{self.card.set_id} · {self.card.collector_number:03d}"


@dataclass(frozen=True)
class Filters:
    text: str = ""
    domains: frozenset[str] = frozenset()
    type: str = ""
    sort: str = "set"

    @classmethod
    def from_query(cls, text: str | None, domains: list[str], type: str | None, sort: str | None) -> "Filters":
        """Unknown values are dropped rather than refused: a stale bookmark or an edited
        link then still shows the collection, just less filtered."""
        return cls(
            text=(text or "").strip(),
            domains=frozenset(d for d in domains if d in DOMAINS),
            type=type if type in TYPES else "",
            sort=sort if sort in SORTS else "set",
        )

    @property
    def active(self) -> bool:
        return bool(self.text or self.domains or self.type)


def image_if_downloaded(card: CardInfo, images_dir: Path) -> str | None:
    """The card's file name in data/images/, or None if it isn't downloaded (the tile shows the name)."""
    image = image_file_name(card.image_url)
    return image if (images_dir / image).is_file() else None


def thumb_if_made(image: str | None, thumbs_dir: Path | None) -> str | None:
    """The thumbnail's address under /thumbs/ (e.g. "260/abc.jpg"), or None if it isn't made."""
    if image is None or thumbs_dir is None:
        return None
    folder = thumb_folder(thumbs_dir)
    return f"{folder.name}/{image}" if (folder / image).is_file() else None


def make_tiles(
    quantities: dict[str, int],
    details: dict[str, CardInfo],
    images_dir: Path,
    finishes: dict[str, dict[str, int]] | None = None,
    prices: dict[str, CardPrice] | None = None,
    thumbs_dir: Path | None = None,
) -> list[Tile]:
    """One tile per owned card that is still in the catalog (OwnedCollection.missing lists the rest).
    finishes / prices (optional): {card_id: {finish: quantity}} and the cards' prices.
    thumbs_dir: for grids, to show thumbnails; None shows the full images."""
    tiles = []
    for card_id, quantity in quantities.items():
        card = details.get(card_id)
        if card is None:
            continue
        owned = (finishes or {}).get(card_id, {"normal": quantity})
        price = (prices or {}).get(card_id)
        each = [p for p in (price.for_finish(f) for f in owned) if p is not None] if price else []
        image = image_if_downloaded(card, images_dir)
        tiles.append(Tile(card, quantity, image, foil=owned.get("foil", 0), price=max(each) if each else None,
                          thumb=thumb_if_made(image, thumbs_dir)))
    return tiles


def matches(tile: Tile, filters: Filters) -> bool:
    return (
        filters.text.lower() in tile.card.name.lower()
        and (not filters.type or tile.card.type == filters.type)
        # A two-domain card shows up under either of its domains.
        and (not filters.domains or not filters.domains.isdisjoint(tile.card.domains))
    )


def sort_key(tile: Tile, sort: str, set_order: dict[str, int] | None = None) -> tuple[object, ...]:
    """set_order: browse.set_order(catalog), needed for the "set" sort."""
    card = tile.card
    by_name = (card.name.lower(), card.set_id, card.collector_number)
    if sort == "set":
        order = set_order or {}
        return (order.get(card.id, len(order)), *by_name)  # a card it doesn't know goes last
    if sort == "rarity":
        rank = RARITY_ORDER.index(card.rarity) if card.rarity in RARITY_ORDER else -1
        return (-rank, *by_name)
    if sort == "qty":
        return (-tile.quantity, *by_name)
    if sort == "price":  # dearest first; cards without a price last
        return (tile.price is None, -(tile.price or 0), *by_name)
    return by_name


def filter_tiles(tiles: list[Tile], filters: Filters, set_order: dict[str, int] | None = None) -> list[Tile]:
    return sorted((t for t in tiles if matches(t, filters)), key=lambda t: sort_key(t, filters.sort, set_order))
