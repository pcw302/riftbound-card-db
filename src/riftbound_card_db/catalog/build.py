"""Write a validated catalog into data/catalog.db (SQLite).

The database is rebuilt from scratch every time, from one raw folder, so the
same raw folder always gives the same database. It is written to a temporary
file first and only replaces the old database once complete, so a failed build
never leaves a half-written catalog behind.

It also refuses to replace a catalog with a much smaller one (see
check_not_shrunk): a half-empty download must not quietly replace a good catalog.
"""

import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from riftbound_card_db.catalog.checks import Catalog
from riftbound_card_db.catalog.models import Card
from riftbound_card_db.errors import PipelineError

SCHEMA = """
CREATE TABLE sets (
    set_id       TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    card_count   INTEGER NOT NULL,
    published_on TEXT NOT NULL
);
CREATE TABLE cards (
    id               TEXT PRIMARY KEY,   -- Riftcodex id; the only truly unique key
    riftbound_id     TEXT NOT NULL,      -- printed code, e.g. ogn-001-298 (not unique)
    tcgplayer_id     TEXT,
    name             TEXT NOT NULL,
    set_id           TEXT NOT NULL REFERENCES sets(set_id),
    collector_number INTEGER NOT NULL,
    type             TEXT NOT NULL,
    supertype        TEXT,
    rarity           TEXT NOT NULL,
    energy           INTEGER,
    might            INTEGER,
    power            INTEGER,
    text_plain       TEXT NOT NULL,
    flavour          TEXT,
    artist           TEXT NOT NULL,
    image_url        TEXT NOT NULL,
    orientation      TEXT NOT NULL,
    alternate_art    INTEGER NOT NULL,
    overnumbered     INTEGER NOT NULL,
    signature        INTEGER NOT NULL
);
CREATE TABLE card_domains (
    card_id TEXT NOT NULL REFERENCES cards(id),
    domain  TEXT NOT NULL,
    PRIMARY KEY (card_id, domain)
);
CREATE TABLE card_tags (
    card_id TEXT NOT NULL REFERENCES cards(id),
    tag     TEXT NOT NULL,
    PRIMARY KEY (card_id, tag)
);
CREATE TABLE build_info (
    raw_dir    TEXT NOT NULL,
    raw_sha256 TEXT NOT NULL,   -- identifies exactly which download built this database
    card_count INTEGER NOT NULL,
    built_at   TEXT NOT NULL
);
CREATE INDEX cards_name ON cards(name);
CREATE INDEX cards_set ON cards(set_id, collector_number);
"""


def card_row(card: Card) -> tuple[object, ...]:
    """One row for the `cards` table, in the same column order as SCHEMA."""
    return (
        card.id,
        card.riftbound_id,
        card.tcgplayer_id,
        card.name,
        card.set.set_id,
        card.collector_number,
        card.classification.type,
        card.classification.supertype,
        card.classification.rarity,
        card.attributes.energy,
        card.attributes.might,
        card.attributes.power,
        card.text.plain,
        card.text.flavour,
        card.media.artist,
        card.media.image_url,
        card.orientation,
        card.metadata.alternate_art,
        card.metadata.overnumbered,
        card.metadata.signature,
    )


# A new catalog may be at most this much smaller than the one it replaces.
# Sets are only ever added, so a real shrink is rare; a big one means bad data.
MAX_SHRINK = 0.10


def previous_card_count(db_path: Path) -> int | None:
    """How many cards the current catalog.db has, or None if there is no usable one."""
    if not db_path.is_file():
        return None
    con = sqlite3.connect(db_path)
    try:
        row = con.execute("SELECT card_count FROM build_info").fetchone()
    except sqlite3.Error:
        return None  # not a catalog we recognise: nothing to compare with
    finally:
        con.close()
    if row is None:
        return None
    return int(row[0])


def check_not_shrunk(new_count: int, db_path: Path) -> None:
    """Refuse a catalog that is more than MAX_SHRINK smaller than the current one."""
    old_count = previous_card_count(db_path)
    if old_count is None:
        return
    smallest_allowed = old_count * (1 - MAX_SHRINK)
    if new_count < smallest_allowed:
        raise PipelineError(
            f"The new catalog has {new_count} cards, but the current one has {old_count}. "
            "Such a big drop usually means an incomplete download, so the current catalog was kept.",
            "Run `update` again later. If the drop is expected, add `--allow-shrink`.",
        )


def build_db(catalog: Catalog, db_path: Path, allow_shrink: bool = False) -> None:
    if not allow_shrink:
        check_not_shrunk(len(catalog.cards), db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = db_path.with_suffix(".db.tmp")
    tmp_path.unlink(missing_ok=True)

    con = sqlite3.connect(tmp_path)
    try:
        con.executescript(SCHEMA)
        con.executemany(
            "INSERT INTO sets VALUES (?, ?, ?, ?)",
            [(card_set.set_id, card_set.name, card_set.card_count, card_set.published_on) for card_set in catalog.sets],
        )
        # Sorted by id so the insert order (and so the file) is the same every build.
        cards = sorted(catalog.cards, key=lambda card: card.id)
        card_rows = [card_row(card) for card in cards]
        con.executemany(
            "INSERT INTO cards VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", card_rows
        )

        # set() drops repeats (the primary key forbids them); sorted() keeps the order fixed.
        domain_rows = []
        tag_rows = []
        for card in cards:
            for domain in sorted(set(card.classification.domain)):
                domain_rows.append((card.id, domain))
            for tag in sorted(set(card.tags)):
                tag_rows.append((card.id, tag))
        con.executemany("INSERT INTO card_domains VALUES (?, ?)", domain_rows)
        con.executemany("INSERT INTO card_tags VALUES (?, ?)", tag_rows)
        con.execute(
            "INSERT INTO build_info VALUES (?, ?, ?, ?)",
            (str(catalog.raw_dir), catalog.raw_sha256, len(cards), datetime.now(timezone.utc).isoformat()),
        )
        con.commit()
    finally:
        con.close()
    os.replace(tmp_path, db_path)  # atomic swap: readers see the old or the new db, never half
