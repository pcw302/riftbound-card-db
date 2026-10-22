"""Read card details from data/catalog.db, for showing scan results and collections."""

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from riftbound_card_db.errors import PipelineError


@dataclass(frozen=True)
class CardInfo:
    id: str
    name: str
    set_id: str
    collector_number: int
    rarity: str
    type: str
    image_url: str
    # Alphabetical. A card can have two domains, so they come from their own table
    # (card_domains) rather than from the cards row with the other fields.
    domains: tuple[str, ...]

    def label(self) -> str:
        """'Jinx - Loose Cannon (OGN #202, Rare)'"""
        return f"{self.name} ({self.set_id} #{self.collector_number}, {self.rarity})"


# The cards columns for CardInfo, in the order of its fields (domains is added separately).
COLUMNS = "id, name, set_id, collector_number, rarity, type, image_url"


def placeholders(count: int) -> str:
    """'?,?,?' for `count` values: one placeholder per value in `WHERE id IN (...)`,
    which sqlite then fills in from the list of values."""
    return ",".join(["?"] * count)


def open_catalog(catalog_db: Path) -> sqlite3.Connection:
    if not catalog_db.is_file():
        raise PipelineError(f"{catalog_db} does not exist.", "Run `uv run riftbound-card-db update` first.")
    return sqlite3.connect(catalog_db)


def domains_of(con: sqlite3.Connection, card_ids: list[str]) -> dict[str, tuple[str, ...]]:
    """{card_id: its domains, alphabetically}; a card without domains is absent."""
    unique_ids = sorted(set(card_ids))
    rows = con.execute(
        f"SELECT card_id, domain FROM card_domains WHERE card_id IN ({placeholders(len(unique_ids))}) "
        "ORDER BY card_id, domain",
        unique_ids,
    )
    domains: dict[str, list[str]] = {}
    for card_id, domain in rows:
        domains.setdefault(card_id, []).append(domain)
    return {card_id: tuple(names) for card_id, names in domains.items()}


def cards_from_rows(con: sqlite3.Connection, rows: list[tuple[str, str, str, int, str, str, str]]) -> list[CardInfo]:
    """CardInfos for rows of COLUMNS, with each card's domains looked up (one query for all)."""
    domains = domains_of(con, [row[0] for row in rows])
    # The row's values are in the same order as CardInfo's fields, so they unpack straight into it.
    return [CardInfo(*row, domains=domains.get(row[0], ())) for row in rows]


def card_details(catalog_db: Path, card_ids: list[str]) -> dict[str, CardInfo]:
    """Details for each id that exists in the catalog. Unknown ids are simply absent."""
    if not card_ids:
        return {}
    con = open_catalog(catalog_db)
    try:
        unique_ids = sorted(set(card_ids))
        rows = con.execute(f"SELECT {COLUMNS} FROM cards WHERE id IN ({placeholders(len(unique_ids))})", unique_ids)
        return {card.id: card for card in cards_from_rows(con, rows.fetchall())}
    finally:
        con.close()


def search_by_name(catalog_db: Path, text: str, limit: int = 10) -> list[CardInfo]:
    """Cards whose name contains `text` (case-insensitive), for correcting a wrong match by hand."""
    # In LIKE, % means "any text" and _ means "any one character". Put a backslash
    # before them (and before backslashes) so that a typed % or _ is searched for literally.
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    con = open_catalog(catalog_db)
    try:
        rows = con.execute(
            f"SELECT {COLUMNS} FROM cards WHERE name LIKE ? ESCAPE '\\' "
            "ORDER BY name, set_id, collector_number LIMIT ?",
            (f"%{escaped}%", limit),
        )
        return cards_from_rows(con, rows.fetchall())
    finally:
        con.close()
