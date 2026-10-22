"""Helpers several commands share: who is acting on whose collection, and picking the
card detector and the text reader."""

import argparse
import sqlite3
from pathlib import Path

from riftbound_card_db.catalog.match import CardMatcher
from riftbound_card_db.collection import db
from riftbound_card_db.vision.detect import CardDetector, ClassicDetector
from riftbound_card_db.vision.read_text import CardReader, CardTextReader


def make_reader(args: argparse.Namespace, catalog_db: Path) -> CardReader | None:
    """The card text reader (OCR), unless --no-text was given."""
    if args.no_text:
        return None
    return CardTextReader(CardMatcher(catalog_db))


def make_detector(name: str) -> CardDetector:
    if name == "ai":
        from riftbound_card_db.vision.ai_detect import AIDetector  # slow import, see the note at the top

        return AIDetector()
    return ClassicDetector()


def acting_users(con: sqlite3.Connection, args: argparse.Namespace) -> tuple[int, int, str]:
    """(viewer id, owner id, owner name): --user is who is using the program, and the
    collection is theirs unless --owner names someone else's (permission is checked by db.py)."""
    owner_name = args.owner or args.user
    return db.user_id(con, args.user), db.user_id(con, owner_name), owner_name
