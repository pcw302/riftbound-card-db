"""data/collection.db: users, their collections, sharing permissions, and scan history.

This is user data, so unlike catalog.db it is never rebuilt. It lives in its
own file so `update` can replace the catalog without touching anyone's cards.
Collections refer to catalog cards by card id; SQLite can't enforce a foreign
key across two database files, so add_cards() and save_scan() check every id
against catalog.db themselves (check_card_ids) before saving anything.

Built for several users:
  - every collection row and scan belongs to a user_id
  - collection_shares says who may see whose collection ('view') or also change
    it ('edit'); every read and write goes through can_view()/can_edit()
  - the web app signs people in with Google; user_for_google_account() turns a
    Google account into a user id. The command line still picks a user with --user.

The schema has a version number (SQLite's built-in `user_version`). When the
schema changes, add a step to MIGRATIONS that upgrades existing databases, so
nobody's collection has to be thrown away.
"""

import json
import re
import sqlite3
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from riftbound_card_db.catalog.lookup import card_details
from riftbound_card_db.collection import names
from riftbound_card_db.errors import NotFound, PermissionDenied, PipelineError

DEFAULT_USER = "me"
PERMISSIONS = ("view", "edit")
FINISHES = ("normal", "foil")  # how a copy is printed; TCGplayer prices each separately
IMPORT_SOURCES = ("text", "csv", "set")  # a pasted list, a CSV file, or "fill in a set"
# An import can be undone for this long. Later, the collection has probably changed for
# other reasons (trades, scans), and removing "what the import added" could surprise.
UNDO_WINDOW = timedelta(days=1)

SCHEMA_V1 = """
CREATE TABLE users (
    id         INTEGER PRIMARY KEY,
    name       TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL
);
CREATE TABLE collection_entries (
    user_id    INTEGER NOT NULL REFERENCES users(id),
    card_id    TEXT NOT NULL,                       -- cards.id in catalog.db
    quantity   INTEGER NOT NULL CHECK (quantity > 0),
    added_at   TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (user_id, card_id)
);
CREATE TABLE collection_shares (
    owner_id   INTEGER NOT NULL REFERENCES users(id),   -- whose collection
    viewer_id  INTEGER NOT NULL REFERENCES users(id),   -- who gets access
    permission TEXT NOT NULL CHECK (permission IN ('view', 'edit')),
    granted_at TEXT NOT NULL,
    PRIMARY KEY (owner_id, viewer_id),
    CHECK (owner_id != viewer_id)
);
CREATE TABLE scans (
    id           INTEGER PRIMARY KEY,
    user_id      INTEGER NOT NULL REFERENCES users(id),
    photo_file   TEXT NOT NULL,      -- copy kept in data/scans/, named by its sha256
    scanned_at   TEXT NOT NULL
);
CREATE TABLE scan_cards (
    scan_id         INTEGER NOT NULL REFERENCES scans(id),
    position        INTEGER NOT NULL,   -- 1 = first card found in the photo
    corners         TEXT NOT NULL,      -- JSON [[x, y] x4], where the card was in the photo
    predicted_id    TEXT NOT NULL,      -- the app's best guess
    predicted_score REAL NOT NULL,
    chosen_id       TEXT,               -- what the user confirmed; NULL = skipped
    PRIMARY KEY (scan_id, position)
);
"""

# Version 2: record WHO made a scan, not only whose collection it went into.
# With 'edit' sharing someone else can add cards to your collection, so this
# matters. Scans saved before version 2 keep scanned_by empty (NULL): unknown.
SCHEMA_V2 = """
ALTER TABLE scans ADD COLUMN scanned_by INTEGER REFERENCES users(id);
"""

# Version 3: sign in with Google (OAuth2 / OpenID Connect). google_sub is Google's
# permanent id for an account ("subject"); it never changes, unlike a name or email.
# email is only stored once Google says it's verified, and lets an existing user
# (such as 'me', made by the command line) be claimed by a Google account.
# Both are NULL for users who have never signed in. The indexes are partial
# (WHERE ... IS NOT NULL) so many users can have no account yet, but no two the same one.
SCHEMA_V3 = """
ALTER TABLE users ADD COLUMN google_sub TEXT;
ALTER TABLE users ADD COLUMN email TEXT;
CREATE UNIQUE INDEX users_google_sub ON users(google_sub) WHERE google_sub IS NOT NULL;
CREATE UNIQUE INDEX users_email ON users(email) WHERE email IS NOT NULL;
"""

# Version 4: record whether each copy is Normal or Foil, because TCGplayer prices them
# differently (docs/price-plan.md). One row per (user, card, finish), so 2 normal and
# 1 foil copy of a card are two rows. SQLite can't change a primary key in place, so
# the table is rebuilt: create the new one, copy every row, drop the old, rename.
# Copies saved before version 4 become 'normal' (nothing better is known; prices fall
# back to the foil price for cards that only exist in foil, see catalog/prices.py).
# scan_cards.chosen_finish records the finish chosen when reviewing (NULL = skipped).
SCHEMA_V4 = """
CREATE TABLE collection_entries_v4 (
    user_id    INTEGER NOT NULL REFERENCES users(id),
    card_id    TEXT NOT NULL,                       -- cards.id in catalog.db
    finish     TEXT NOT NULL CHECK (finish IN ('normal', 'foil')),
    quantity   INTEGER NOT NULL CHECK (quantity > 0),
    added_at   TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (user_id, card_id, finish)
);
INSERT INTO collection_entries_v4 (user_id, card_id, finish, quantity, added_at, updated_at)
    SELECT user_id, card_id, 'normal', quantity, added_at, updated_at FROM collection_entries;
DROP TABLE collection_entries;
ALTER TABLE collection_entries_v4 RENAME TO collection_entries;
ALTER TABLE scan_cards ADD COLUMN chosen_finish TEXT CHECK (chosen_finish IN ('normal', 'foil'));
"""

# Version 5: bulk add (docs/bulk-add-plan.md) records each import, so it can be listed
# and undone. imports.user_id is whose collection, added_by who did it (like scans).
# import_cards is what the import added; undo removes exactly that (as far as the copies
# are still there). undone_at stays NULL until the import is undone, so it can't be undone twice.
SCHEMA_V5 = """
CREATE TABLE imports (
    id         INTEGER PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id),
    added_by   INTEGER NOT NULL REFERENCES users(id),
    source     TEXT NOT NULL CHECK (source IN ('text', 'csv', 'set')),
    line_count INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    undone_at  TEXT
);
CREATE TABLE import_cards (
    import_id INTEGER NOT NULL REFERENCES imports(id),
    card_id   TEXT NOT NULL,                       -- cards.id in catalog.db
    finish    TEXT NOT NULL CHECK (finish IN ('normal', 'foil')),
    quantity  INTEGER NOT NULL CHECK (quantity > 0),
    PRIMARY KEY (import_id, card_id, finish)
);
CREATE INDEX imports_user ON imports(user_id, created_at);
"""

SCHEMA_V6 = "ALTER TABLE users ADD COLUMN is_admin INTEGER NOT NULL DEFAULT 0;"

SCHEMA_V7 = """
CREATE TABLE trade_requests(
    id  INTEGER PRIMARY KEY,

    requester_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    recipient_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,

    status      TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'accepted', 'declined')),
    created_at  TEXT NOT NULL,
    resolved_at TEXT,

    CHECK (requester_id <> recipient_id),
    CHECK ((status = 'pending') = (resolved_at IS NULL))
);

CREATE TABLE trade_request_items (
    trade_id    INTEGER NOT NULL REFERENCES trade_requests(id) ON DELETE CASCADE,
    
    side    TEXT NOT NULL CHECK (side IN ('offer', 'demand')),
    card_id TEXT NOT NULL,

    finish      TEXT NOT NULL CHECK (finish IN ('normal', 'foil')),
    quantity    INTEGER NOT NULL CHECK (quantity > 0),

    PRIMARY KEY (trade_id, side, card_id, finish)
);

CREATE INDEX trade_requests_recipient ON trade_requests(recipient_id, id);
CREATE INDEX trade_requests_requester ON trade_requests(requester_id, id);
"""

# Saved decks (docs/deck-builder-plan.md). "saved_" keeps them apart from the planned
# tournament decks, which will live in their own decks.db (docs/top-decks-plan.md).
SCHEMA_V8 = """
CREATE TABLE saved_decks (
    id          INTEGER PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name        TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 60),
    description TEXT NOT NULL DEFAULT '' CHECK (length(description) <= 2000),
    public      INTEGER NOT NULL DEFAULT 0 CHECK (public IN (0, 1)),
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE TABLE saved_deck_cards (
    deck_id  INTEGER NOT NULL REFERENCES saved_decks(id) ON DELETE CASCADE,
    section  TEXT NOT NULL
             CHECK (section IN ('legend', 'champion', 'main', 'battlefield', 'rune', 'sideboard')),
    card_id  TEXT NOT NULL,
    quantity INTEGER NOT NULL CHECK (quantity BETWEEN 1 AND 99),
    PRIMARY KEY (deck_id, section, card_id)
);

CREATE INDEX saved_decks_user ON saved_decks(user_id, updated_at);
CREATE INDEX saved_decks_public ON saved_decks(public, updated_at);
"""

# Version 9 (2026-12-01): Neeko's extra Legends are a new section, so the section CHECK changes,
# which SQLite can only do by rebuilding the table (like SCHEMA_V4). And the lines of an import
# that couldn't be read are kept with the deck until the owner fixes or drops them.
SCHEMA_V9 = """
CREATE TABLE saved_deck_cards_v9 (
    deck_id  INTEGER NOT NULL REFERENCES saved_decks(id) ON DELETE CASCADE,
    section  TEXT NOT NULL
             CHECK (section IN ('legend', 'extra_legend', 'champion', 'main', 'battlefield', 'rune', 'sideboard')),
    card_id  TEXT NOT NULL,
    quantity INTEGER NOT NULL CHECK (quantity BETWEEN 1 AND 99),
    PRIMARY KEY (deck_id, section, card_id)
);
INSERT INTO saved_deck_cards_v9 (deck_id, section, card_id, quantity)
    SELECT deck_id, section, card_id, quantity FROM saved_deck_cards;
DROP TABLE saved_deck_cards;
ALTER TABLE saved_deck_cards_v9 RENAME TO saved_deck_cards;

CREATE TABLE saved_deck_problems (
    deck_id  INTEGER NOT NULL REFERENCES saved_decks(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,   -- the order they're shown in
    section  TEXT,               -- where the card was going; NULL: its type decides
    line     TEXT NOT NULL,      -- what to fix, as it was pasted ("3 Jinxx - Rebel") or read ("2 OGN-500")
    message  TEXT NOT NULL,      -- why it couldn't be read
    PRIMARY KEY (deck_id, position)
);
"""

# MIGRATIONS[i] is the SQL that upgrades a database from version i to i + 1.
# Never edit an existing step (databases out there already ran it); add a new one.
MIGRATIONS: list[str] = [
    SCHEMA_V1,  # 0 -> 1: empty file to first schema
    SCHEMA_V2,  # 1 -> 2: scans.scanned_by
    SCHEMA_V3,  # 2 -> 3: users.google_sub and users.email, for signing in with Google
    SCHEMA_V4,  # 3 -> 4: collection_entries.finish and scan_cards.chosen_finish (Normal / Foil)
    SCHEMA_V5,  # 4 -> 5: imports and import_cards, for bulk add and its undo
    SCHEMA_V6,  # 5 -> 6: users.is_admin, for the admin dashboard
    SCHEMA_V7,  # 6 -> 7: player trade requests
    SCHEMA_V8,  # 7 -> 8: saved decks (the deck builder)
    SCHEMA_V9,  # 8 -> 9: Neeko's extra Legends (a deck section) and import lines still to fix
]
SCHEMA_VERSION = len(MIGRATIONS)


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def connect(db_path: Path, any_thread: bool = False) -> sqlite3.Connection:
    """Open (creating or upgrading if needed) the collection database.

    any_thread: the web app sets this. FastAPI may run the steps of one request
    (sign-in check, then the page) on different threads, which sqlite3 refuses by
    default. It's safe because each request has its own connection and uses it one
    step at a time, never from two threads at once.
    """
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db_path, check_same_thread=not any_thread)
    con.execute("PRAGMA foreign_keys = ON")  # SQLite only enforces REFERENCES when asked to
    version: int = con.execute("PRAGMA user_version").fetchone()[0]
    if version > SCHEMA_VERSION:
        con.close()
        raise PipelineError(
            f"{db_path} was made by a newer version of this program (schema {version}, this one knows {SCHEMA_VERSION}).",
            "Update the code with `git pull` and `uv sync`.",
        )
    for step in range(version, SCHEMA_VERSION):
        # BEGIN/COMMIT inside the script makes each upgrade all-or-nothing: the
        # schema change and the new version number are saved together or not at all.
        # PRAGMA can't take ? parameters; step + 1 is our own integer, so an f-string is safe here.
        try:
            con.executescript(f"BEGIN; {MIGRATIONS[step]}; PRAGMA user_version = {step + 1}; COMMIT;")
        except sqlite3.Error as e:
            con.rollback()
            con.close()
            raise PipelineError(
                f"Upgrading {db_path} to schema {step + 1} failed: {e}",
                "Report this as a bug; your data was not changed.",
            ) from e
    if con.execute("SELECT count(*) FROM users").fetchone()[0] == 0:
        with con:
            con.execute("INSERT INTO users (name, created_at) VALUES (?, ?)", (DEFAULT_USER, now()))
    return con


# --- Users ---------------------------------------------------------------------


def find_user_id(con: sqlite3.Connection, name: str) -> int | None:
    """The user's id, or None if there is no user with that name."""
    row = con.execute("SELECT id FROM users WHERE name = ?", (name,)).fetchone()
    return None if row is None else int(row[0])


def user_id(con: sqlite3.Connection, name: str) -> int:
    """Like find_user_id, but an unknown name is an error with a suggested fix."""
    found = find_user_id(con, name)
    if found is None:
        raise PipelineError(f"There is no user called {name!r}.", f"Add one with `uv run riftbound-card-db user add {name}`.")
    return found


def add_user(con: sqlite3.Connection, name: str) -> int:
    name = name.strip()
    if not name:
        raise PipelineError("A user name can't be empty.", "Choose a name, e.g. `user add alex`.")
    try:
        with con:
            cursor = con.execute("INSERT INTO users (name, created_at) VALUES (?, ?)", (name, now()))
    except sqlite3.IntegrityError as e:
        raise PipelineError(f"A user called {name!r} already exists.", "Choose a different name.") from e
    assert cursor.lastrowid is not None
    return cursor.lastrowid


def user_names(con: sqlite3.Connection) -> list[str]:
    # Each row is a one-column tuple, so (name,) unpacks it.
    return [name for (name,) in con.execute("SELECT name FROM users ORDER BY id")]


def user_name(con: sqlite3.Connection, user: int) -> str | None:
    """The name of user id `user`, or None if there is no such user (e.g. deleted)."""
    row = con.execute("SELECT name FROM users WHERE id = ?", (user,)).fetchone()
    return None if row is None else str(row[0])


def rename_user(con: sqlite3.Connection, user: int, wanted: str) -> str:
    """Give user id `user` the name `wanted` (Settings → Your name); returns the new name.

    The name must pass names.check_user_name, and no one else may have it in any mix of
    capitals ("Parker" and "parker" would look like the same person). Everything else
    refers to users by id, so collections, shares and trades follow the new name.
    """
    name = names.check_user_name(wanted)
    taken = con.execute("SELECT 1 FROM users WHERE lower(name) = lower(?) AND id != ?", (name, user)).fetchone()
    if taken:
        raise PipelineError(f"The name {name!r} is already taken.", "Choose a different name.")
    try:
        with con:
            changed = con.execute("UPDATE users SET name = ? WHERE id = ?", (name, user)).rowcount
    except sqlite3.IntegrityError as e:  # someone took it between the check and the update
        raise PipelineError(f"The name {name!r} is already taken.", "Choose a different name.") from e
    if changed == 0:
        raise NotFound("That user no longer exists.", "Sign in again.")
    return name


def set_email(con: sqlite3.Connection, name: str, email: str) -> None:
    """Let the Google account with this email sign in as user `name` (claims an existing user)."""
    email = email.strip().lower()
    if "@" not in email:
        raise PipelineError(f"{email!r} doesn't look like an email address.", "Example: `user email me you@gmail.com`.")
    user = user_id(con, name)
    try:
        with con:
            con.execute("UPDATE users SET email = ? WHERE id = ?", (email, user))
    except sqlite3.IntegrityError as e:
        raise PipelineError(f"Another user already has the email {email!r}.", "Each email can belong to one user only.") from e


def users_with_emails(con: sqlite3.Connection) -> list[tuple[str, str | None]]:
    """(name, email) for every user, in the order they were added."""
    return [(str(name), email) for name, email in con.execute("SELECT name, email FROM users ORDER BY id")]


def is_admin(con: sqlite3.Connection, user_id: int) -> bool:
    row = con.execute("SELECT is_admin FROM users WHERE id = ?", (user_id,)).fetchone()
    return bool(row and row[0])


@dataclass(frozen=True)
class ScanOutcome:
    """One scanned card: when, what the app guessed and what the person confirmed (None = skipped)."""

    scan_id: int
    scanned_at: str
    predicted_id: str
    chosen_id: str | None


def scan_outcomes(con: sqlite3.Connection) -> list[ScanOutcome]:
    """Every scanned card of every user, oldest first. This is the admin's aggregate read
    (guess vs. confirmed, for the statistics page): it returns no collection contents and
    names no user, so it is the one read without a per-user permission check. The caller
    (web/deps.py::AdminUser) must have checked is_admin. It reads scan_cards, never
    collection_entries."""
    rows = con.execute(
        "SELECT s.id, s.scanned_at, c.predicted_id, c.chosen_id FROM scan_cards c "
        "JOIN scans s ON s.id = c.scan_id ORDER BY s.scanned_at, s.id, c.position"
    )
    return [ScanOutcome(int(i), str(a), str(b), None if c is None else str(c)) for i, a, b, c in rows]


@dataclass(frozen=True)
class UserSummary:
    """One user as the admin's Users page shows them."""

    id: int
    name: str
    email: str | None
    is_admin: bool
    created_at: str
    copies: int  # every copy in their collection, both finishes
    unique_cards: int  # different card ids
    scans: int  # saved scans they made
    last_scan: str | None  # when they last saved a scan


def user_summaries(con: sqlite3.Connection) -> list[UserSummary]:
    """Every user with counts of what they own and scanned, newest user first.

    An admin aggregate read, like scan_outcomes: totals only, never which cards anyone
    owns, so it has no per-user permission check. Only the admin Users page calls it, and
    its caller (web/deps.py::AdminUser) must have checked is_admin. Counted with
    subqueries rather than joins, so a user's cards and scans don't multiply each other."""
    rows = con.execute(
        "SELECT u.id, u.name, u.email, u.is_admin, u.created_at,"
        " (SELECT coalesce(sum(quantity), 0) FROM collection_entries WHERE user_id = u.id),"
        " (SELECT count(DISTINCT card_id) FROM collection_entries WHERE user_id = u.id),"
        " (SELECT count(*) FROM scans WHERE scanned_by = u.id),"
        " (SELECT max(scanned_at) FROM scans WHERE scanned_by = u.id)"
        " FROM users u ORDER BY u.created_at DESC, u.id DESC"
    )
    return [UserSummary(int(i), str(name), email, bool(admin), str(created), int(copies), int(unique), int(scans), last)
            for i, name, email, admin, created, copies, unique, scans, last in rows]


def saved_photo_files(con: sqlite3.Connection) -> set[str]:
    """The stored photo file names of every saved scan (sha256 + suffix). Admin read: lets
    the Users page say which kept uploads were saved as a scan."""
    return {str(name) for (name,) in con.execute("SELECT DISTINCT photo_file FROM scans")}


@dataclass(frozen=True)
class ConfirmedScanCard:
    """One scanned card the person confirmed, with where it was in the stored photo.
    (Named apart from ScanCardRecord, which is what save_scan takes in.)"""

    scan_id: int
    position: int
    photo_file: str
    corners: list[list[float]]  # [[x, y] x4] in the photo
    chosen_id: str


def confirmed_scan_cards(con: sqlite3.Connection) -> list[ConfirmedScanCard]:
    """Every confirmed scanned card of every user, by scan then position. Like scan_outcomes this
    is an admin aggregate read for training and validation data: it returns no collection
    contents and names no user, so it has no per-user permission check. The caller
    (web/deps.py::AdminUser or an admin CLI command) must be trusted. It reads scans and
    scan_cards, never collection_entries."""
    rows = con.execute(
        "SELECT s.id, c.position, s.photo_file, c.corners, c.chosen_id FROM scan_cards c "
        "JOIN scans s ON s.id = c.scan_id WHERE c.chosen_id IS NOT NULL ORDER BY s.id, c.position"
    )
    return [ConfirmedScanCard(int(i), int(p), str(f), json.loads(c), str(k)) for i, p, f, c, k in rows]


def set_admin(con: sqlite3.Connection, name: str, admin: bool) -> None:
    """Give or take away admin rights; an unknown name is an error (via user_id)."""
    uid = user_id(con, name)
    with con:
        con.execute("UPDATE users SET is_admin = ? WHERE id = ?", (int(admin), uid))


def admin_names(con: sqlite3.Connection) -> list[str]:
    return [str(name) for (name,) in con.execute("SELECT name FROM users WHERE is_admin = 1 ORDER BY id")]


def _free_user_name(con: sqlite3.Connection, wanted: str) -> str:
    """`wanted` made safe for the command line (`--user NAME`), with 2, 3... added if it's taken."""
    base = re.sub(r"[^a-z0-9._-]", "", wanted.lower()) or "player"
    name, n = base, 1
    while con.execute("SELECT 1 FROM users WHERE name = ?", (name,)).fetchone():
        n += 1
        name = f"{base}{n}"
    return name



def backup(db_path: Path, folder: Path) -> Path:
    """Copy the collection database to folder/collection-<UTC time>.db and return the copy.

    collection.db is the one file that is never rebuilt: it holds everyone's collections,
    scans and trades. SQLite's backup API (not a file copy) makes a consistent copy even
    while the web app is writing to it. The copy is checked before it's reported.
    """
    if not db_path.is_file():
        raise PipelineError(f"There is no collection database at {db_path} to back up.",
                            "Check --data-dir; the database is made by the first command that uses a collection.")
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")  # microseconds: two backups never clash
    target = folder / f"collection-{stamp}.db"
    source, copy = sqlite3.connect(db_path), sqlite3.connect(target)
    try:
        source.backup(copy)
        result = copy.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        source.close()
        copy.close()
    if result != "ok":
        target.unlink()
        raise PipelineError(f"The backup copy failed SQLite's integrity check ({result}).",
                            "Run `sqlite3 data/collection.db 'PRAGMA integrity_check'`: the database itself may be damaged.")
    return target


def user_for_google_account(con: sqlite3.Connection, subject: str, email: str, email_verified: bool,
                            create_new: bool = True) -> int:
    """The user id a Google account signs in as, creating or linking the user on first sign-in.

    1. An account seen before is found by its subject (Google's permanent id).
    2. Otherwise, a user given this email with `user email` and not yet linked is claimed.
       Only a *verified* email may do this, or anyone could claim a user by typing their address.
    3. Otherwise a new user is created, named after the part of the email before the @,
       but only when `create_new` (the web app's OPEN_SIGNUP). Without it the app is
       invite-only: step 3 raises PermissionDenied, so only accounts an admin set up with
       `user add` + `user email` get in, under the names the admin chose.
    """
    row = con.execute("SELECT id FROM users WHERE google_sub = ?", (subject,)).fetchone()
    if row is not None:
        return int(row[0])
    email = email.strip().lower()
    with con:  # one transaction: two sign-ins at once can't both create a user
        if email_verified:
            row = con.execute("SELECT id FROM users WHERE email = ? AND google_sub IS NULL", (email,)).fetchone()
            if row is not None:
                con.execute("UPDATE users SET google_sub = ? WHERE id = ?", (subject, row[0]))
                return int(row[0])
        if not create_new:
            raise PermissionDenied(
                f"{email} hasn't been invited to this app.",
                f"Ask the app's admin to run `uv run riftbound-card-db user add NAME` and "
                f"`uv run riftbound-card-db user email NAME {email}`, then sign in again.",
            )
        # The email is stored only if verified, and only if no other user has it already.
        taken = con.execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone()
        stored_email = email if email_verified and not taken else None
        cursor = con.execute(
            "INSERT INTO users (name, created_at, google_sub, email) VALUES (?, ?, ?, ?)",
            (_free_user_name(con, email.split("@")[0]), now(), subject, stored_email),
        )
    assert cursor.lastrowid is not None
    return cursor.lastrowid


def delete_user(con: sqlite3.Connection, name: str) -> None:
    """Delete a user and everything that belongs to them, in one transaction.

    Only `demo-users --remove` uses this, for the fake test users. The order matters
    because of the foreign keys: rows that point at a user go before the user.
    Scans they made in someone else's collection stay, with scanned_by unknown (NULL);
    imports they made are deleted, because imports.added_by can't be NULL.
    Trades they took part in are deleted too (from the other player's history as well):
    a trade without one of its two players means nothing. So are their saved decks.
    """
    uid = user_id(con, name)
    with con:
        con.execute(
            "DELETE FROM saved_deck_problems WHERE deck_id IN (SELECT id FROM saved_decks WHERE user_id = ?)", (uid,)
        )
        con.execute(
            "DELETE FROM saved_deck_cards WHERE deck_id IN (SELECT id FROM saved_decks WHERE user_id = ?)", (uid,)
        )
        con.execute("DELETE FROM saved_decks WHERE user_id = ?", (uid,))
        con.execute(
            "DELETE FROM trade_request_items WHERE trade_id IN "
            "(SELECT id FROM trade_requests WHERE requester_id = ? OR recipient_id = ?)",
            (uid, uid),
        )
        con.execute("DELETE FROM trade_requests WHERE requester_id = ? OR recipient_id = ?", (uid, uid))
        con.execute(
            "DELETE FROM scan_cards WHERE scan_id IN (SELECT id FROM scans WHERE user_id = ?)", (uid,)
        )
        con.execute("DELETE FROM scans WHERE user_id = ?", (uid,))
        con.execute("UPDATE scans SET scanned_by = NULL WHERE scanned_by = ?", (uid,))
        con.execute(
            "DELETE FROM import_cards WHERE import_id IN (SELECT id FROM imports WHERE user_id = ? OR added_by = ?)",
            (uid, uid),
        )
        con.execute("DELETE FROM imports WHERE user_id = ? OR added_by = ?", (uid, uid))
        con.execute("DELETE FROM collection_shares WHERE owner_id = ? OR viewer_id = ?", (uid, uid))
        con.execute("DELETE FROM collection_entries WHERE user_id = ?", (uid,))
        con.execute("DELETE FROM users WHERE id = ?", (uid,))


# --- Permissions -----------------------------------------------------------------


def permission(con: sqlite3.Connection, viewer_id: int, owner_id: int) -> str | None:
    """'edit', 'view', or None. Everyone has full access to their own collection."""
    if viewer_id == owner_id:
        return "edit"
    row = con.execute(
        "SELECT permission FROM collection_shares WHERE owner_id = ? AND viewer_id = ?", (owner_id, viewer_id)
    ).fetchone()
    return None if row is None else str(row[0])


def can_view(con: sqlite3.Connection, viewer_id: int, owner_id: int) -> bool:
    return permission(con, viewer_id, owner_id) is not None


def can_edit(con: sqlite3.Connection, viewer_id: int, owner_id: int) -> bool:
    return permission(con, viewer_id, owner_id) == "edit"


def share(con: sqlite3.Connection, owner_id: int, viewer_id: int, level: str = "view") -> None:
    """Let viewer see ('view') or also change ('edit') owner's collection. Re-sharing changes the level."""
    if level not in PERMISSIONS:
        raise PipelineError(f"Unknown permission {level!r}.", f"Use one of: {', '.join(PERMISSIONS)}.")
    if owner_id == viewer_id:
        raise PipelineError("You can't share a collection with its owner.", "Choose another user.")
    # "Upsert": insert a new row, or, if this (owner, viewer) pair already has one, change
    # that row's permission instead. `excluded` is the row we tried to insert.
    with con:
        con.execute(
            "INSERT INTO collection_shares VALUES (?, ?, ?, ?) "
            "ON CONFLICT (owner_id, viewer_id) DO UPDATE SET permission = excluded.permission",
            (owner_id, viewer_id, level, now()),
        )


def unshare(con: sqlite3.Connection, owner_id: int, viewer_id: int) -> None:
    with con:
        con.execute("DELETE FROM collection_shares WHERE owner_id = ? AND viewer_id = ?", (owner_id, viewer_id))


@dataclass(frozen=True)
class Share:
    user_id: int  # the other user: the owner in shared_with(), the viewer in shares_of()
    name: str
    permission: str  # 'view' or 'edit'


def shared_with(con: sqlite3.Connection, viewer_id: int) -> list[Share]:
    """The collections other users have shared with viewer, by owner name."""
    rows = con.execute(
        "SELECT u.id, u.name, s.permission FROM collection_shares s JOIN users u ON u.id = s.owner_id "
        "WHERE s.viewer_id = ? ORDER BY u.name",
        (viewer_id,),
    )
    return [Share(*row) for row in rows]


def shares_of(con: sqlite3.Connection, owner_id: int) -> list[Share]:
    """Who owner has shared their collection with, by viewer name."""
    rows = con.execute(
        "SELECT u.id, u.name, s.permission FROM collection_shares s JOIN users u ON u.id = s.viewer_id "
        "WHERE s.owner_id = ? ORDER BY u.name",
        (owner_id,),
    )
    return [Share(*row) for row in rows]


# --- Collections -------------------------------------------------------------------


def require(allowed: bool, action: str) -> None:
    """Raise a permission error unless `allowed`."""
    if not allowed:
        raise PermissionDenied(f"You don't have permission to {action}.", "Ask the owner to share their collection with you.")


def collection(con: sqlite3.Connection, viewer_id: int, owner_id: int) -> dict[str, int]:
    """{card_id: quantity} of owner's collection, if viewer may see it (normal and foil together)."""
    require(can_view(con, viewer_id, owner_id), "view this collection")
    rows = con.execute(
        "SELECT card_id, SUM(quantity) FROM collection_entries WHERE user_id = ? GROUP BY card_id ORDER BY card_id",
        (owner_id,),
    )
    return {card_id: quantity for card_id, quantity in rows}


def collection_finishes(con: sqlite3.Connection, viewer_id: int, owner_id: int) -> dict[str, dict[str, int]]:
    """{card_id: {"normal": n, "foil": m}} (only finishes with copies), if viewer may see it."""
    require(can_view(con, viewer_id, owner_id), "view this collection")
    rows = con.execute(
        "SELECT card_id, finish, quantity FROM collection_entries WHERE user_id = ? ORDER BY card_id, finish",
        (owner_id,),
    )
    finishes: dict[str, dict[str, int]] = {}
    for card_id, finish, quantity in rows:
        finishes.setdefault(card_id, {})[finish] = quantity
    return finishes


def check_finish(finish: str) -> None:
    if finish not in FINISHES:
        raise PipelineError(f"Unknown finish {finish!r}.", f"Use one of: {', '.join(FINISHES)}.")


def check_card_ids(catalog_db: Path, card_ids: list[str]) -> None:
    """Refuse card ids that aren't in the card catalog (typos, or cards removed from the catalog)."""
    known = card_details(catalog_db, card_ids)
    unknown = sorted({card_id for card_id in card_ids if card_id not in known})
    if unknown:
        raise PipelineError(
            f"{len(unknown)} card id(s) are not in the card catalog: {', '.join(unknown)}.",
            "Choose cards from the catalog (scan, or search by name). If the catalog changed, run `update`.",
        )


# {(card_id, finish): how many copies to add}, e.g. {("c1", "normal"): 3, ("c1", "foil"): 1}.
Copies = Mapping[tuple[str, str], int]


def _add_copies_sql(con: sqlite3.Connection, owner_id: int, copies: Copies) -> None:
    """Add the copies, one SQL statement for all of them.

    Internal (hence the underscore): it checks neither permissions, card ids, finishes
    nor quantities, so only call it inside a transaction whose caller has checked them.
    """
    stamp = now()
    # "Upsert": add a row with the quantity, or, if the user already has this card in this
    # finish, add to its quantity and update updated_at (`excluded` is the row we tried to insert).
    con.executemany(
        "INSERT INTO collection_entries (user_id, card_id, finish, quantity, added_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (user_id, card_id, finish) "
        "DO UPDATE SET quantity = quantity + excluded.quantity, updated_at = excluded.updated_at",
        [(owner_id, card_id, finish, quantity, stamp, stamp) for (card_id, finish), quantity in copies.items()],
    )


def _require_copies_sql(con: sqlite3.Connection, owner_id: int, copies: Copies, fix: str) -> None:
    """Refuse (PipelineError with `fix`) unless owner has at least these copies.

    Internal, like _add_copies_sql: it checks no permission. Trading uses it, both when a
    trade is proposed and again when it is accepted (the cards may have gone since).
    """
    for (card_id, finish), quantity in copies.items():
        row = con.execute(
            "SELECT quantity FROM collection_entries WHERE user_id = ? AND card_id = ? AND finish = ?",
            (owner_id, card_id, finish),
        ).fetchone()
        have = row[0] if row else 0
        if have < quantity:
            raise PipelineError(
                f"{user_name(con, owner_id)} has only {have} {finish} {'copy' if have == 1 else 'copies'} of "
                f"{card_id}, not {quantity}.",
                fix,
            )


def _take_copies_sql(con: sqlite3.Connection, owner_id: int, copies: Copies) -> None:
    """Remove exactly these copies from owner's collection (a row disappears at 0).

    Internal: call it inside a transaction, after _require_copies_sql has checked that
    owner has every copy, so no quantity can go below 0.
    """
    stamp = now()
    for (card_id, finish), quantity in copies.items():
        key = (owner_id, card_id, finish)
        # Delete first when every copy goes: the table refuses a quantity of 0 (CHECK quantity > 0).
        con.execute(
            "DELETE FROM collection_entries WHERE user_id = ? AND card_id = ? AND finish = ? AND quantity <= ?",
            (*key, quantity),
        )
        con.execute(
            "UPDATE collection_entries SET quantity = quantity - ?, updated_at = ? "
            "WHERE user_id = ? AND card_id = ? AND finish = ?",
            (quantity, stamp, *key),
        )


def check_copies(copies: Copies, catalog_db: Path) -> None:
    """Refuse unknown finishes, quantities below 1 and card ids that aren't in the catalog."""
    for (card_id, finish), quantity in copies.items():
        check_finish(finish)
        if quantity < 1:
            raise PipelineError(f"Can't add {quantity} copies of {card_id}.", "Use a quantity of 1 or more.")
    check_card_ids(catalog_db, [card_id for card_id, _ in copies])


def add_copies(con: sqlite3.Connection, viewer_id: int, owner_id: int, copies: Copies, catalog_db: Path) -> None:
    """Add many copies to owner's collection in one transaction (all or nothing)."""
    require(can_edit(con, viewer_id, owner_id), "change this collection")
    check_copies(copies, catalog_db)
    with con:
        _add_copies_sql(con, owner_id, copies)


def add_cards(
    con: sqlite3.Connection, viewer_id: int, owner_id: int, card_ids: list[str], catalog_db: Path, finish: str = "normal"
) -> None:
    """Add one copy of each card (repeats add more copies) to owner's collection, all in `finish`."""
    check_finish(finish)  # checked even when card_ids is empty
    add_copies(con, viewer_id, owner_id, Counter((card_id, finish) for card_id in card_ids), catalog_db)


def remove_card(
    con: sqlite3.Connection, viewer_id: int, owner_id: int, card_id: str, count: int = 1, finish: str = "normal"
) -> int:
    """Remove `count` copies in `finish` (the row disappears at 0). Returns how many copies
    are left in that finish."""
    require(can_edit(con, viewer_id, owner_id), "change this collection")
    check_finish(finish)
    if count < 1:
        raise PipelineError(f"Can't remove {count} copies.", "Use a count of 1 or more.")
    key = (owner_id, card_id, finish)
    row = con.execute(
        "SELECT quantity FROM collection_entries WHERE user_id = ? AND card_id = ? AND finish = ?", key
    ).fetchone()
    if row is None:
        raise PipelineError(f"Card {card_id} ({finish}) is not in this collection.",
                            "Check the card id and finish with `collection` (foil copies need `--foil`).")
    left = max(0, int(row[0]) - count)
    with con:
        if left == 0:
            con.execute("DELETE FROM collection_entries WHERE user_id = ? AND card_id = ? AND finish = ?", key)
        else:
            con.execute(
                "UPDATE collection_entries SET quantity = ?, updated_at = ? WHERE user_id = ? AND card_id = ? AND finish = ?",
                (left, now(), *key),
            )
    return left


# --- Scans -----------------------------------------------------------------------------


@dataclass
class ScanCardRecord:
    corners: str  # JSON
    predicted_id: str
    predicted_score: float
    chosen_id: str | None  # None = the user skipped this card
    chosen_finish: str = "normal"  # ignored (stored as NULL) when the card was skipped


def save_scan(
    con: sqlite3.Connection,
    viewer_id: int,
    owner_id: int,
    photo_file: str,
    cards: list[ScanCardRecord],
    catalog_db: Path,
) -> int:
    """Record a reviewed scan and add the chosen cards, in one transaction (all or nothing)."""
    require(can_edit(con, viewer_id, owner_id), "change this collection")
    chosen_ids = [card.chosen_id for card in cards if card.chosen_id is not None]  # skipped cards add nothing
    check_card_ids(catalog_db, chosen_ids)
    for card in cards:
        check_finish(card.chosen_finish)
    with con:
        cursor = con.execute(
            "INSERT INTO scans (user_id, scanned_by, photo_file, scanned_at) VALUES (?, ?, ?, ?)",
            (owner_id, viewer_id, photo_file, now()),  # user_id = whose collection, scanned_by = who did it
        )
        scan_id = cursor.lastrowid
        assert scan_id is not None
        rows = []
        for position, card in enumerate(cards, start=1):  # position 1 = first card found in the photo
            finish = card.chosen_finish if card.chosen_id is not None else None
            rows.append((scan_id, position, card.corners, card.predicted_id, card.predicted_score, card.chosen_id, finish))
        con.executemany(
            "INSERT INTO scan_cards (scan_id, position, corners, predicted_id, predicted_score, chosen_id, chosen_finish) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        _add_copies_sql(con, owner_id, Counter(
            (card.chosen_id, card.chosen_finish) for card in cards if card.chosen_id is not None
        ))
    return scan_id


# --- Imports (bulk add) ----------------------------------------------------------------


@dataclass(frozen=True)
class ImportRecord:
    id: int
    added_by: str  # user name
    source: str  # one of IMPORT_SOURCES
    line_count: int
    copies: int  # copies added in all
    created_at: str
    undone_at: str | None

    def can_undo(self, now: datetime | None = None) -> bool:
        """Not undone yet, and still within UNDO_WINDOW."""
        age = (now or datetime.now(timezone.utc)) - datetime.fromisoformat(self.created_at)
        return self.undone_at is None and age <= UNDO_WINDOW


def save_import(
    con: sqlite3.Connection,
    viewer_id: int,
    owner_id: int,
    copies: Copies,
    source: str,
    line_count: int,
    catalog_db: Path,
) -> int:
    """Add a bulk list's copies and record the import, in one transaction. Returns its id."""
    require(can_edit(con, viewer_id, owner_id), "change this collection")
    if source not in IMPORT_SOURCES:
        raise PipelineError(f"Unknown import source {source!r}.", f"Use one of: {', '.join(IMPORT_SOURCES)}.")
    if not copies:
        raise PipelineError("There are no cards to add.", "Check that at least one line matched a card.")
    check_copies(copies, catalog_db)
    with con:
        cursor = con.execute(
            "INSERT INTO imports (user_id, added_by, source, line_count, created_at) VALUES (?, ?, ?, ?, ?)",
            (owner_id, viewer_id, source, line_count, now()),
        )
        import_id = cursor.lastrowid
        assert import_id is not None
        con.executemany(
            "INSERT INTO import_cards (import_id, card_id, finish, quantity) VALUES (?, ?, ?, ?)",
            [(import_id, card_id, finish, quantity) for (card_id, finish), quantity in copies.items()],
        )
        _add_copies_sql(con, owner_id, copies)
    return import_id


def recent_imports(con: sqlite3.Connection, viewer_id: int, owner_id: int, limit: int = 20) -> list[ImportRecord]:
    """Owner's imports, newest first, if viewer may see the collection."""
    require(can_view(con, viewer_id, owner_id), "view this collection")
    rows = con.execute(
        "SELECT i.id, u.name, i.source, i.line_count, SUM(c.quantity), i.created_at, i.undone_at "
        "FROM imports i JOIN users u ON u.id = i.added_by JOIN import_cards c ON c.import_id = i.id "
        "WHERE i.user_id = ? GROUP BY i.id ORDER BY i.created_at DESC, i.id DESC LIMIT ?",
        (owner_id, limit),
    )
    return [ImportRecord(*row) for row in rows]


def undo_import(con: sqlite3.Connection, viewer_id: int, import_id: int) -> int:
    """Remove the copies an import added, as far as they're still there. Returns how many were removed.

    A copy removed by hand since the import is not removed twice: each card loses at most
    what's left of it. Copies added later by other means stay unless the import's own
    copies are gone (copies of one card in one finish can't be told apart).
    """
    row = con.execute("SELECT user_id, created_at, undone_at FROM imports WHERE id = ?", (import_id,)).fetchone()
    # An import in a collection you can't see gets the same answer as no import at all,
    # so nobody can find out which import numbers exist in other people's collections.
    if row is None or not can_view(con, viewer_id, row[0]):
        raise NotFound(f"There is no import {import_id}.", "Check Settings > Recent imports for the imports you can undo.")
    owner_id, created_at, undone_at = row
    require(can_edit(con, viewer_id, owner_id), "change this collection")
    if undone_at is not None:
        raise PipelineError(f"Import {import_id} was already undone.", "Nothing to do: its cards were removed then.")
    if datetime.now(timezone.utc) - datetime.fromisoformat(created_at) > UNDO_WINDOW:
        raise PipelineError(
            f"Import {import_id} was more than a day ago, so it can't be undone any more.",
            "Remove the cards you don't want one by one from their card pages.",
        )
    removed = 0
    with con:
        imported = con.execute("SELECT card_id, finish, quantity FROM import_cards WHERE import_id = ?", (import_id,))
        for card_id, finish, quantity in imported.fetchall():
            key = (owner_id, card_id, finish)
            have = con.execute(
                "SELECT quantity FROM collection_entries WHERE user_id = ? AND card_id = ? AND finish = ?", key
            ).fetchone()
            take = min(quantity, have[0]) if have else 0
            if take == 0:
                continue
            removed += take
            if take == have[0]:
                con.execute("DELETE FROM collection_entries WHERE user_id = ? AND card_id = ? AND finish = ?", key)
            else:
                con.execute(
                    "UPDATE collection_entries SET quantity = quantity - ?, updated_at = ? "
                    "WHERE user_id = ? AND card_id = ? AND finish = ?",
                    (take, now(), *key),
                )
        con.execute("UPDATE imports SET undone_at = ? WHERE id = ?", (now(), import_id))
    return removed
