"""Write a validated catalog into data/catalog.db (SQLite).

The database is rebuilt from scratch every time, from one raw folder, so the
same raw folder always gives the same database. It is written to a temporary
file first and only replaces the old database once complete, so a failed build
never leaves a half-written catalog behind.
"""

import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from riftbound_card_db.catalog.checks import Catalog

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


def build_db(catalog: Catalog, db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = db_path.with_suffix(".db.tmp")
    tmp_path.unlink(missing_ok=True)

    con = sqlite3.connect(tmp_path)
    try:
        con.executescript(SCHEMA)
        con.executemany(
            "INSERT INTO sets VALUES (?, ?, ?, ?)",
            [(s.set_id, s.name, s.card_count, s.published_on) for s in catalog.sets],
        )
        # Sorted by id so the insert order (and so the file) is the same every build.
        cards = sorted(catalog.cards, key=lambda c: c.id)
        con.executemany(
            "INSERT INTO cards VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    c.id, c.riftbound_id, c.tcgplayer_id, c.name, c.set.set_id, c.collector_number,
                    c.classification.type, c.classification.supertype, c.classification.rarity,
                    c.attributes.energy, c.attributes.might, c.attributes.power,
                    c.text.plain, c.text.flavour, c.media.artist, c.media.image_url, c.orientation,
                    c.metadata.alternate_art, c.metadata.overnumbered, c.metadata.signature,
                )
                for c in cards
            ],
        )
        con.executemany(
            "INSERT INTO card_domains VALUES (?, ?)",
            [(c.id, d) for c in cards for d in sorted(set(c.classification.domain))],
        )
        con.executemany(
            "INSERT INTO card_tags VALUES (?, ?)",
            [(c.id, t) for c in cards for t in sorted(set(c.tags))],
        )
        con.execute(
            "INSERT INTO build_info VALUES (?, ?, ?, ?)",
            (str(catalog.raw_dir), catalog.raw_sha256, len(cards), datetime.now(timezone.utc).isoformat()),
        )
        con.commit()
    finally:
        con.close()
    os.replace(tmp_path, db_path)  # atomic swap: readers see the old or the new db, never half
