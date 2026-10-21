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

    def label(self) -> str:
        """'Jinx - Loose Cannon (OGN #202, Rare)'"""
        return f"{self.name} ({self.set_id} #{self.collector_number}, {self.rarity})"


COLUMNS = "id, name, set_id, collector_number, rarity, type, image_url"


def open_catalog(catalog_db: Path) -> sqlite3.Connection:
    if not catalog_db.is_file():
        raise PipelineError(f"{catalog_db} does not exist.", "Run `uv run riftbound-card-db update` first.")
    return sqlite3.connect(catalog_db)


def card_details(catalog_db: Path, card_ids: list[str]) -> dict[str, CardInfo]:
    """Details for each id that exists in the catalog. Unknown ids are simply absent."""
    if not card_ids:
        return {}
    con = open_catalog(catalog_db)
    try:
        unique_ids = sorted(set(card_ids))
        # One "?" per id, separated by commas ("?,?,?"); sqlite fills them in from unique_ids.
        placeholders = ",".join(["?"] * len(unique_ids))
        rows = con.execute(f"SELECT {COLUMNS} FROM cards WHERE id IN ({placeholders})", unique_ids)
        # CardInfo's fields are in the same order as COLUMNS, so a row unpacks straight into it.
        return {row[0]: CardInfo(*row) for row in rows}
    finally:
        con.close()


def card_domains(catalog_db: Path, card_ids: list[str]) -> dict[str, list[str]]:
    """{card_id: its domains, alphabetically}. A card can have two domains, so they live
    in their own table (card_domains) rather than in CardInfo's single row."""
    if not card_ids:
        return {}
    con = open_catalog(catalog_db)
    try:
        unique_ids = sorted(set(card_ids))
        placeholders = ",".join(["?"] * len(unique_ids))
        rows = con.execute(
            f"SELECT card_id, domain FROM card_domains WHERE card_id IN ({placeholders}) ORDER BY card_id, domain",
            unique_ids,
        )
        domains: dict[str, list[str]] = {}
        for card_id, domain in rows:
            domains.setdefault(card_id, []).append(domain)
        return domains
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
        return [CardInfo(*row) for row in rows]
    finally:
        con.close()
