"""Fake users with made-up collections, for trying out sharing (`demo-users`).

Each demo user covers one sharing case as seen by the real user (`me` by default):

- demo-ana shares **view** with you: you see her cards but get no +/− buttons.
- demo-ben shares **edit** with you: you can add and remove his cards.
- demo-cleo shares nothing with you: /u/demo-cleo answers 403. She shares with ana,
  so after Settings → Switch user to demo-ana (test mode) you can see it from there.
- demo-dev shares an **empty** collection with you: the "no cards yet" page.
- You share view with ana and edit with ben, so Settings lists your shares, and
  switching to them shows your collection from the other side.

Every name starts with `demo-` so they can't be mistaken for real people, and
`remove_demo_users` only ever deletes names with that prefix. Collections are picked
with a fixed seed, so every run makes the same cards (reproducible).
"""

import random
import sqlite3
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from riftbound_card_db.catalog.prices import card_prices, finish_for
from riftbound_card_db.collection import db
from riftbound_card_db.errors import PipelineError

PREFIX = "demo-"


@dataclass(frozen=True)
class DemoUser:
    name: str
    unique_cards: int  # how many different cards they own
    shares_with_you: str | None  # 'view', 'edit', or None (no access)
    you_share: str | None  # what you let them do with your collection


DEMO_USERS = [
    DemoUser("demo-ana", 40, "view", "view"),
    DemoUser("demo-ben", 25, "edit", "edit"),
    DemoUser("demo-cleo", 30, None, None),
    DemoUser("demo-dev", 0, "view", None),
]
# Shares between demo users, so switching user in test mode shows more cases.
DEMO_SHARES = [("demo-cleo", "demo-ana", "view")]

FOIL_SHARE = 0.25  # about a quarter of copies are asked for as foil (finish_for may change it)


def all_card_ids(catalog_db: Path) -> list[str]:
    con = sqlite3.connect(catalog_db)
    try:
        return [card_id for (card_id,) in con.execute("SELECT id FROM cards ORDER BY id")]
    finally:
        con.close()


def pick_copies(card_ids: list[str], count: int, rng: random.Random) -> Counter[tuple[str, str]]:
    """`count` different cards, mostly 1 copy, sometimes 2–4, each wanting normal or foil."""
    copies: Counter[tuple[str, str]] = Counter()
    for card_id in rng.sample(card_ids, min(count, len(card_ids))):
        finish = "foil" if rng.random() < FOIL_SHARE else "normal"
        copies[(card_id, finish)] += rng.choices([1, 2, 3, 4], weights=[60, 25, 10, 5])[0]
    return copies


def add_demo_users(con: sqlite3.Connection, you: str, catalog_db: Path, prices_db: Path, seed: int = 0) -> list[str]:
    """Create the demo users, their collections and shares. Returns their names."""
    if you.startswith(PREFIX):
        raise PipelineError(f"{you!r} is a demo user itself.", "Use your own user: `--user NAME` (see `user list`).")
    you_id = db.user_id(con, you)
    existing = [u.name for u in DEMO_USERS if db.find_user_id(con, u.name) is not None]
    if existing:
        raise PipelineError(
            f"Demo users already exist: {', '.join(existing)}.",
            f"Remove them first with `uv run riftbound-card-db demo-users --remove --user {you}`, then run this again.",
        )
    card_ids = all_card_ids(catalog_db)
    if not card_ids:
        raise PipelineError("The catalog has no cards to give the demo users.", "Run `uv run riftbound-card-db update` first.")
    prices = card_prices(prices_db, catalog_db, card_ids)  # empty without prices.db; that's fine
    rng = random.Random(seed)
    for user in DEMO_USERS:
        uid = db.add_user(con, user.name)
        wanted = pick_copies(card_ids, user.unique_cards, rng)
        # The one finish rule: a card sold only in foil is saved as foil, and the other way round.
        copies: Counter[tuple[str, str]] = Counter()
        for (card_id, finish), n in wanted.items():
            copies[(card_id, finish_for(prices, card_id, finish))] += n
        if copies:
            db.add_copies(con, uid, uid, copies, catalog_db)
        if user.shares_with_you:
            db.share(con, uid, you_id, user.shares_with_you)
        if user.you_share:
            db.share(con, you_id, uid, user.you_share)
    for owner, viewer, level in DEMO_SHARES:
        db.share(con, db.user_id(con, owner), db.user_id(con, viewer), level)
    return [u.name for u in DEMO_USERS]


def remove_demo_users(con: sqlite3.Connection) -> list[str]:
    """Delete every user whose name starts with `demo-`, with their cards and shares."""
    names = [name for name in db.user_names(con) if name.startswith(PREFIX)]
    for name in names:
        db.delete_user(con, name)
    return names
