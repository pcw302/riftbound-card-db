"""The Cards page: every card in the catalog, filtered the way card-database sites do it.

The filters were chosen by looking at Piltover Archive and OpenRift (2026-11-28): both offer
name search, domain, type, supertype, rarity, set, energy / might / power ranges and tags,
with a result count. We add "owned / missing", because our users are collectors.

Every filter is optional and they all narrow the list together (AND). Inside one filter
with several ticked values (domains, rarities) a card needs only one of them (OR), as on
the collection page. The SQL is built only from the fixed strings below plus `?` values,
never from typed text.
"""

from dataclasses import dataclass, field, replace
from pathlib import Path

from riftbound_card_db.catalog.lookup import COLUMNS, CardInfo, cards_from_rows, open_catalog, placeholders
from riftbound_card_db.catalog.models import ALLOWED_DOMAINS, ALLOWED_RARITIES, ALLOWED_SUPERTYPES, ALLOWED_TYPES
from riftbound_card_db.catalog.prices import CardPrice

DOMAINS = ["Fury", "Calm", "Mind", "Body", "Chaos", "Order", "Colorless"]  # the chips' order
RARITIES = ["Common", "Uncommon", "Rare", "Epic", "Showcase", "Promo"]  # lowest to highest
TYPES = ["Unit", "Spell", "Gear", "Rune", "Legend", "Battlefield"]
SUPERTYPES = ["Champion", "Signature", "Basic", "Token"]
# The three printed numbers that get a min / max box. These are also the column names:
# only these fixed names ever go into the SQL text.
STATS = ("energy", "might", "power")
STAT_LIMIT = 99  # nothing printed is above 12; a bigger typed number is clamped to this
OWNED_CHOICES = {"": "All cards", "owned": "Cards I own", "missing": "Cards I don't own"}
SORTS = {
    "set": "Set, newest first",
    "name": "Name",
    "energy": "Energy, low to high",
    "might": "Might, high to low",
    "rarity": "Rarity, rarest first",
    "price": "Price, dearest first",
}
PAGE_SIZE = 96  # splits evenly into rows of 2, 3, 4, 6 and 8 tiles
# The "set" sort's sections, in page order (asked for by the user, 2026-11-28). Each set
# shows its ordinary cards, then its special printings of any type (so an alternate-art
# rune is with the alternate arts). Then, at the bottom of the whole list, every set's
# basic runes and every set's battlefields, newest set first.
SECTIONS = ("Cards", "Alternate arts and special printings", "Runes", "Battlefields")
PER_SET = SECTIONS[:2]  # ordered set by set; the other two cover every set
# Name tags that mark a special printing. The catalog's own flags (alternate_art,
# overnumbered, signature) miss promo finishes like "(Metal)" and the overnumbered Baron
# Nashor "(Ultimate)". "(Starter)" is left out: those are a starter deck's ordinary legends.
SPECIAL_TAGS = ("Alternate Art", "Overnumbered", "Signature", "Metal", "GG EZ", "Ultimate", "Launch Exclusive")
assert set(DOMAINS) == ALLOWED_DOMAINS and set(RARITIES) == ALLOWED_RARITIES
assert set(TYPES) == ALLOWED_TYPES and set(SUPERTYPES) == ALLOWED_SUPERTYPES

Range = tuple[int | None, int | None]  # (lowest, highest), both inclusive; None = no bound


@dataclass(frozen=True)
class CatalogFilters:
    text: str = ""
    in_text: bool = False  # also look for `text` in the rules text, not just the name
    domains: frozenset[str] = frozenset()
    rarities: frozenset[str] = frozenset()
    set_id: str = ""
    type: str = ""
    supertype: str = ""
    tag: str = ""
    ranges: dict[str, Range] = field(default_factory=dict)  # {"energy": (2, 4)}: only stats with a bound
    owned: str = ""  # a key of OWNED_CHOICES
    sort: str = "set"
    page: int = 1

    @classmethod
    def from_query(cls, values: dict[str, list[str]]) -> "CatalogFilters":
        """From the address's query string ({name: [values]}). Unknown values are dropped
        rather than refused, as on the collection page: an old bookmark still shows cards."""
        def one(name: str) -> str:
            return (values.get(name) or [""])[-1].strip()

        ranges = {}
        for stat in STATS:
            low, high = number(one(f"{stat}_min")), number(one(f"{stat}_max"))
            if low is not None and high is not None and low > high:
                low, high = high, low  # "5 to 2" can only mean 2 to 5
            if low is not None or high is not None:
                ranges[stat] = (low, high)
        return cls(
            text=one("q")[:100],
            in_text=one("in_text") == "1",
            domains=frozenset(d for d in values.get("domain", []) if d in DOMAINS),
            rarities=frozenset(r for r in values.get("rarity", []) if r in RARITIES),
            set_id=one("set")[:10].upper(),  # an unknown set simply matches nothing
            type=one("type") if one("type") in TYPES else "",
            supertype=one("supertype") if one("supertype") in SUPERTYPES else "",
            tag=one("tag")[:60],  # an unknown tag simply matches nothing
            ranges=ranges,
            owned=one("owned") if one("owned") in OWNED_CHOICES else "",
            sort=one("sort") if one("sort") in SORTS else "set",
            page=max(1, number(one("page")) or 1),
        )

    def bound(self, stat: str, end: int) -> int | None:
        """The typed min (end 0) or max (end 1) of a stat, to put back in its box."""
        return self.ranges.get(stat, (None, None))[end]

    @property
    def count(self) -> int:
        """How many filters are on (the search box and sort don't count): for "Filters (3)"."""
        return (len(self.domains) + len(self.rarities) + len(self.ranges)
                + sum(bool(v) for v in (self.set_id, self.type, self.supertype, self.tag, self.owned)))

    @property
    def active(self) -> bool:
        return bool(self.text) or self.count > 0


def number(text: str) -> int | None:
    """A typed whole number between 0 and STAT_LIMIT, or None for an empty or bad box."""
    try:
        value = int(text)
    except ValueError:
        return None
    return min(max(value, 0), STAT_LIMIT)


@dataclass(frozen=True)
class CatalogCard:
    card: CardInfo
    energy: int | None
    might: int | None
    power: int | None
    section: str = SECTIONS[0]  # one of SECTIONS
    # Every card id this entry stands for. Basic runes look the same in every set, so all
    # printings of one ("Fury Rune" from OGN, VEN, OPP …) are shown as one entry: `card` is
    # the newest printing, and owned counts add up all of them.
    printings: tuple[str, ...] = ()

    @property
    def ids(self) -> tuple[str, ...]:
        return self.printings or (self.card.id,)


def is_special_printing(name: str, riftbound_id: str, rarity: str, flagged: bool) -> bool:
    """An alternate art, overnumbered, signature, showcase or promo-finish printing.

    `flagged` is the catalog's alternate_art / overnumbered / signature. Showcase rarity is
    only ever given to special printings (Radiance's showcase runes have no flag or tag).
    A collector number above the set's printed total ("unl-238-219") is overnumbered even
    when unflagged."""
    if flagged or rarity == "Showcase" or any(name.endswith(f"({tag})") for tag in SPECIAL_TAGS):
        return True
    parts = riftbound_id.split("-")  # "ogn-007a-298" -> number "007a", total "298"
    if len(parts) == 3 and parts[2].isdigit():
        digits = parts[1].rstrip("abcdefghijklmnopqrstuvwxyz*")
        return digits.isdigit() and int(digits) > int(parts[2])
    return False


def section_of(card_type: str, special: bool) -> str:
    if special:
        return SECTIONS[1]
    return {"Rune": SECTIONS[2], "Battlefield": SECTIONS[3]}.get(card_type, SECTIONS[0])


def merge_runes(cards: list[CatalogCard]) -> list[CatalogCard]:
    """One entry per basic rune name, in place of its first (newest) printing; the
    later printings are dropped from the list and kept in that entry's `printings`."""
    printings: dict[str, list[str]] = {}
    for c in cards:
        if c.section == SECTIONS[2]:
            printings.setdefault(c.card.name, []).append(c.card.id)
    merged = []
    for c in cards:
        ids = printings.get(c.card.name) if c.section == SECTIONS[2] else None
        if ids is None:
            merged.append(c)
        elif ids[0] == c.card.id:
            merged.append(replace(c, printings=tuple(ids)))
    return merged


def like_pattern(text: str) -> str:
    """'%text%' for LIKE, with LIKE's own wildcards (% and _) in `text` searched for literally."""
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def where_clause(f: CatalogFilters) -> tuple[str, list[object]]:
    """The WHERE text (fixed strings only) and its `?` values, for the filters that need SQL."""
    conditions: list[str] = []
    values: list[object] = []
    if f.text:
        if f.in_text:
            conditions.append("(c.name LIKE ? ESCAPE '\\' OR c.text_plain LIKE ? ESCAPE '\\')")
            values += [like_pattern(f.text)] * 2
        else:
            conditions.append("c.name LIKE ? ESCAPE '\\'")
            values.append(like_pattern(f.text))
    if f.domains:
        conditions.append(f"c.id IN (SELECT card_id FROM card_domains WHERE domain IN ({placeholders(len(f.domains))}))")
        values += sorted(f.domains)
    if f.rarities:
        conditions.append(f"c.rarity IN ({placeholders(len(f.rarities))})")
        values += sorted(f.rarities)
    for column, value in (("c.set_id", f.set_id), ("c.type", f.type), ("c.supertype", f.supertype)):
        if value:
            conditions.append(f"{column} = ?")
            values.append(value)
    if f.tag:
        conditions.append("c.id IN (SELECT card_id FROM card_tags WHERE tag = ?)")
        values.append(f.tag)
    for stat, (low, high) in f.ranges.items():
        assert stat in STATS  # a column name, so it must be one of ours
        # A card without the number (a spell has no might) never matches a bound on it:
        # in SQL, NULL >= 2 is not true.
        if low is not None:
            conditions.append(f"c.{stat} >= ?")
            values.append(low)
        if high is not None:
            conditions.append(f"c.{stat} <= ?")
            values.append(high)
    return (" AND ".join(conditions) or "1"), values


# The unfiltered list, kept in memory: the default Cards page and every collection page
# (set_order) need it, and rebuilding it took about 25 ms a request (2026-12-01). The key is
# the catalog file's path, modification time and size, so a rebuilt catalog.db (`update`
# replaces the file) is noticed. Only the newest one is kept.
_ALL_CARDS: dict[tuple[str, int, int], list[CatalogCard]] = {}


def find_cards(catalog_db: Path, f: CatalogFilters) -> list[CatalogCard]:
    """The cards matching the SQL filters in "set" order (SECTIONS): newest set first, each
    set's cards then its special printings, then all runes (merged, merge_runes) and all
    battlefields; collector number inside each. The owned filter and other sorts are
    applied by the caller. A new list every call, so callers may change it."""
    where, values = where_clause(f)
    if where != "1":  # filtered: fewer cards, so it's quick to ask the database
        return query_cards(catalog_db, where, values)
    try:
        stat = catalog_db.stat()
    except OSError:
        return query_cards(catalog_db, where, values)  # no catalog: let it raise the usual error
    key = (str(catalog_db), stat.st_mtime_ns, stat.st_size)
    cards = _ALL_CARDS.get(key)
    if cards is None:
        cards = query_cards(catalog_db, where, values)
        _ALL_CARDS.clear()  # one catalog at a time: an older version is never needed again
        _ALL_CARDS[key] = cards
    return list(cards)  # a copy of the list; the cards themselves are frozen


def query_cards(catalog_db: Path, where: str, values: list[object]) -> list[CatalogCard]:
    """find_cards' database read and ordering, for a WHERE from where_clause."""
    columns = ", ".join(f"c.{name.strip()}" for name in COLUMNS.split(","))
    con = open_catalog(catalog_db)
    try:
        rows = con.execute(
            f"SELECT {columns}, c.energy, c.might, c.power, c.riftbound_id, "
            "c.alternate_art OR c.overnumbered OR c.signature "
            f"FROM cards c JOIN sets s USING (set_id) "
            f"WHERE {where} ORDER BY s.published_on DESC, c.set_id, c.collector_number, c.id",
            values,
        ).fetchall()
        infos = cards_from_rows(con, [row[:7] for row in rows])
    finally:
        con.close()
    cards = [CatalogCard(info, energy, might, power,
                         section_of(info.type, is_special_printing(info.name, riftbound_id, info.rarity, bool(flagged))))
             for info, (*_, energy, might, power, riftbound_id, flagged) in zip(infos, rows)]
    # The rows arrive by set, then number; a stable sort keeps number order inside each
    # section. Sets are compared by where they first appear (newest first).
    set_place: dict[str, int] = {}
    for c in cards:
        set_place.setdefault(c.card.set_id, len(set_place))

    def place(c: CatalogCard) -> tuple[int, int, int]:
        if c.section in PER_SET:
            return (0, set_place[c.card.set_id], PER_SET.index(c.section))
        return (SECTIONS.index(c.section), set_place[c.card.set_id], 0)  # runes, then battlefields
    return merge_runes(sorted(cards, key=place))


def set_order(catalog_db: Path) -> dict[str, int]:
    """Each card id's place in the Cards page's "set" order (find_cards, no filters), so a
    collection can be sorted the same way (asked for by the user, 2026-11-30). Every printing
    of a merged basic rune gets the same place."""
    return {card_id: place for place, c in enumerate(find_cards(catalog_db, CatalogFilters())) for card_id in c.ids}


def rune_printings(catalog_db: Path, card: CardInfo) -> tuple[str, ...]:
    """Every printing a basic rune's merged entry stands for (card.id among them), or ()
    for any other card. The card page uses it to show the copies of all of them."""
    if card.type != "Rune":
        return ()
    for c in find_cards(catalog_db, CatalogFilters(text=card.name, type="Rune")):
        if card.id in c.ids and len(c.ids) > 1:
            return c.ids
    return ()


def keep_owned(cards: list[CatalogCard], owned_ids: set[str], owned: str) -> list[CatalogCard]:
    """The owned / missing filter, from the viewer's collection."""
    # A merged rune counts as owned when any of its printings is.
    if owned == "owned":
        return [c for c in cards if not owned_ids.isdisjoint(c.ids)]
    if owned == "missing":
        return [c for c in cards if owned_ids.isdisjoint(c.ids)]
    return cards


def price_of(price: CardPrice | None) -> float | None:
    """The price shown on a catalog tile: a normal copy's, or a foil's for a foil-only card."""
    return price.for_finish(price.finish_for("normal")) if price else None


def sort_cards(cards: list[CatalogCard], sort: str, prices: dict[str, CardPrice]) -> list[CatalogCard]:
    """Sorted for the page. `cards` arrive in "set" order, and Python's sort is stable, so
    cards that tie (same energy, same price) stay in set order."""
    def by(c: CatalogCard) -> tuple[object, ...]:
        if sort == "name":
            return (c.card.name.lower(),)
        if sort == "energy":  # cards without energy (runes, battlefields) last
            return (c.energy is None, c.energy or 0)
        if sort == "might":
            return (c.might is None, -(c.might or 0))
        if sort == "rarity":
            return (-RARITIES.index(c.card.rarity) if c.card.rarity in RARITIES else 1,)
        if sort == "price":  # cards without a price last
            price = price_of(prices.get(c.card.id))
            return (price is None, -(price or 0))
        return ()
    return cards if sort == "set" else sorted(cards, key=by)


@dataclass(frozen=True)
class Page:
    cards: list[CatalogCard]
    number: int  # 1-based, after clamping to the pages there are
    pages: int  # at least 1, even with no cards


def page_of(cards: list[CatalogCard], number: int, size: int = PAGE_SIZE) -> Page:
    pages = max(1, -(-len(cards) // size))  # ceiling division
    number = min(number, pages)  # a page past the end shows the last one
    return Page(cards[(number - 1) * size:number * size], number, pages)


def all_tags(catalog_db: Path) -> list[str]:
    """Every tag (regions, champions, creature kinds), alphabetically, for the tag menu."""
    con = open_catalog(catalog_db)
    try:
        return [row[0] for row in con.execute("SELECT DISTINCT tag FROM card_tags ORDER BY tag COLLATE NOCASE")]
    finally:
        con.close()


@dataclass(frozen=True)
class CardFacts:
    """What the card page shows beyond CardInfo: its numbers, rules text and tags."""
    supertype: str | None
    energy: int | None
    might: int | None
    power: int | None
    text: str
    flavour: str | None
    artist: str
    tags: tuple[str, ...]


def card_facts(catalog_db: Path, card_id: str) -> CardFacts | None:
    con = open_catalog(catalog_db)
    try:
        row = con.execute(
            "SELECT supertype, energy, might, power, text_plain, flavour, artist FROM cards WHERE id = ?", (card_id,)
        ).fetchone()
        if row is None:
            return None
        tags = tuple(t for (t,) in con.execute("SELECT tag FROM card_tags WHERE card_id = ? ORDER BY tag", (card_id,)))
    finally:
        con.close()
    supertype, energy, might, power, text, flavour, artist = row
    return CardFacts(supertype, energy, might, power, text, flavour, artist, tags)
