"""Read card details from data/catalog.db, for showing scan results and collections."""

import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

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


# One catalog or prices read at a time in this process (measured 2026-11-30, SQLite 3.45.1
# under WSL): the same 7 ms query run by 10 threads at once took 6.7-10 s in total, but
# 67 ms when they took turns, and 50 ms in 10 separate processes. So when several people
# loaded the Cards page together, each waited seconds. Taking turns costs a few ms of
# queueing instead. Re-entrant, so a read that opens the catalog again on the same thread
# can't deadlock itself.
READ_LOCK = threading.RLock()


class LockedConnection(sqlite3.Connection):
    """A connection that holds READ_LOCK from opening until close(). Every caller closes in
    a `finally`, so the lock is always given back."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        READ_LOCK.acquire()
        self._holds_lock = True
        try:
            super().__init__(*args, **kwargs)
        except BaseException:
            self._release()
            raise

    def _release(self) -> None:
        if self._holds_lock:  # closing twice must not give the lock back twice
            self._holds_lock = False
            READ_LOCK.release()

    def close(self) -> None:
        try:
            super().close()
        finally:
            self._release()


def open_locked(db_path: Path) -> sqlite3.Connection:
    """Open the catalog or prices file for reading, taking turns with other threads (READ_LOCK)."""
    return sqlite3.connect(db_path, factory=LockedConnection)


def open_catalog(catalog_db: Path) -> sqlite3.Connection:
    if not catalog_db.is_file():
        raise PipelineError(f"{catalog_db} does not exist.", "Run `uv run riftbound-card-db update` first.")
    return open_locked(catalog_db)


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


@dataclass(frozen=True)
class SetInfo:
    set_id: str  # e.g. "OGN"
    name: str  # e.g. "Origins"
    cards: int  # cards of this set in the catalog


def all_sets(catalog_db: Path) -> list[SetInfo]:
    """Every set that has cards, newest first (the one people are most likely adding)."""
    con = open_catalog(catalog_db)
    try:
        rows = con.execute(
            "SELECT s.set_id, s.name, count(*) FROM sets s JOIN cards c USING (set_id) "
            "GROUP BY s.set_id ORDER BY s.published_on DESC, s.set_id"
        )
        return [SetInfo(*row) for row in rows]
    finally:
        con.close()


def cards_in_set(catalog_db: Path, set_id: str) -> list[CardInfo]:
    """The set's cards in collector-number order, as in a binder; [] for an unknown set."""
    con = open_catalog(catalog_db)
    try:
        rows = con.execute(
            f"SELECT {COLUMNS} FROM cards WHERE set_id = ? ORDER BY collector_number, riftbound_id, name", (set_id,)
        )
        return cards_from_rows(con, rows.fetchall())
    finally:
        con.close()
