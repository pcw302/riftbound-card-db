"""The admin page's database schema graph (asked for by the user, 2026-11-30).

It is read from the three SQLite files themselves (PRAGMA table_info / foreign_key_list), so
it can't drift from the code the way a drawing would. Only the structure is read, never any
rows, so no collection data is touched. The links between files can't be foreign keys
(SQLite can't enforce them across files), so they are listed by hand in CROSS_FILE_LINKS and
drawn dashed. docs/database-schema.md describes every table in words.

`layout()` works out where each box and line goes; templates/admin.html draws them as SVG,
so the page needs no JavaScript and no drawing library.
"""

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from riftbound_card_db.errors import PipelineError
from riftbound_card_db.paths import DataPaths


@dataclass(frozen=True)
class Column:
    name: str
    type: str  # as declared, e.g. "TEXT"; "" if none
    primary_key: bool


@dataclass(frozen=True)
class Table:
    database: str  # the file name, e.g. "catalog.db"
    name: str
    columns: tuple[Column, ...]


@dataclass(frozen=True)
class Link:
    """from_table.from_column holds values of to_table.to_column."""
    from_database: str
    from_table: str
    from_column: str
    to_database: str
    to_table: str
    to_column: str
    enforced: bool  # a real FOREIGN KEY; False for a link between two files


# Card ids saved in collection.db come from catalog.db, and prices are found by the
# catalog's TCGplayer id (CLAUDE.md, "Card ids refer to catalog.db"). Keep this list in step
# with collection/db.py and catalog/prices.py; tests/test_admin_schema.py checks each column exists.
CROSS_FILE_LINKS = (
    ("collection.db", "collection_entries", "card_id", "catalog.db", "cards", "id"),
    ("collection.db", "scan_cards", "predicted_id", "catalog.db", "cards", "id"),
    ("collection.db", "scan_cards", "chosen_id", "catalog.db", "cards", "id"),
    ("collection.db", "import_cards", "card_id", "catalog.db", "cards", "id"),
    ("collection.db", "trade_request_items", "card_id", "catalog.db", "cards", "id"),
    ("collection.db", "saved_deck_cards", "card_id", "catalog.db", "cards", "id"),
    ("catalog.db", "cards", "tcgplayer_id", "prices.db", "prices", "tcgplayer_id"),
    ("prices.db", "card_products", "card_id", "catalog.db", "cards", "id"),
)

# What each file is, for the labels above the columns (database-schema.md explains why).
DATABASE_NOTES = {
    "prices.db": "rebuilt by prices",
    "catalog.db": "rebuilt by update",
    "collection.db": "user data, never rebuilt",
}


def database_files(paths: DataPaths) -> dict[str, Path]:
    return {"prices.db": paths.prices_db, "catalog.db": paths.catalog_db, "collection.db": paths.collection_db}


def read_schema(paths: DataPaths) -> tuple[list[Table], list[Link], list[str]]:
    """Every table and link, plus the names of database files that don't exist yet."""
    tables: list[Table] = []
    links: list[Link] = []
    missing: list[str] = []
    for database, path in database_files(paths).items():
        if not path.is_file():
            missing.append(database)
            continue
        # Read-only, so looking at the schema can never create or change a file.
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            names = [row[0] for row in con.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
            for name in names:
                # PRAGMA can't take ? values; `name` comes from sqlite_master, and quoting it
                # (doubling any ") keeps an odd table name from breaking the statement.
                quoted = '"' + name.replace('"', '""') + '"'
                columns = tuple(Column(row[1], row[2] or "", row[5] > 0)
                                for row in con.execute(f"PRAGMA table_info({quoted})"))
                tables.append(Table(database, name, columns))
                links += [Link(database, name, row[3], database, row[2], row[4] or "", True)
                          for row in con.execute(f"PRAGMA foreign_key_list({quoted})")]
        except sqlite3.DatabaseError as e:
            raise PipelineError(f"Couldn't read the tables of {path} ({e}).",
                                f"Check the file, or rebuild it if it can be rebuilt ({DATABASE_NOTES[database]}).") from e
        finally:
            con.close()
    have = {(t.database, t.name, c.name) for t in tables for c in t.columns}
    for link in (Link(*names, enforced=False) for names in CROSS_FILE_LINKS):
        # A link to a file that isn't built yet (no prices.db) is left out, not an error.
        if (link.from_database, link.from_table, link.from_column) in have and (
                link.to_database, link.to_table, link.to_column) in have:
            links.append(link)
    return tables, links, missing


# --- Layout ---------------------------------------------------------------------------------

BOX_WIDTH = 220
HEADER = 28  # the table name
ROW = 18  # one column
GAP_Y = 22  # between boxes in a column
GAP_X = 96  # between columns: room for the lines
MARGIN = 72  # left and right, for lines that join two boxes in the same column
TOP = 44  # the database labels


@dataclass(frozen=True)
class Box:
    table: Table
    x: int
    y: int
    height: int
    linked: frozenset[str]  # columns that hold another table's values (shown as "FK")

    width = BOX_WIDTH
    header = HEADER

    def rows(self) -> list[tuple[Column, int]]:
        """Each column with the baseline of its text."""
        return [(c, self.y + HEADER + n * ROW + 13) for n, c in enumerate(self.table.columns)]

    def row_y(self, column: str) -> int:
        """The middle of a column's row."""
        names = [c.name for c in self.table.columns]
        return self.y + HEADER + names.index(column) * ROW + ROW // 2


@dataclass(frozen=True)
class Line:
    path: str  # SVG path data
    enforced: bool
    title: str  # e.g. "scans.user_id → users.id", shown on hover


@dataclass(frozen=True)
class Group:
    """A database file: its label and the area behind its boxes."""
    name: str
    note: str
    x: int
    width: int


@dataclass(frozen=True)
class Layout:
    width: int
    height: int
    groups: list[Group]
    boxes: list[Box]
    lines: list[Line]
    missing: list[str]


def column_of(table: Table, links: list[Link]) -> int:
    """Left to right: prices, catalog, the collection tables that hold card ids, the other
    collection tables. Every line then joins neighbouring columns, or two boxes in one."""
    if table.database != "collection.db":
        return list(DATABASE_NOTES).index(table.database)
    holds_card_ids = any(link.from_table == table.name and link.to_database != "collection.db" for link in links)
    return 2 if holds_card_ids else 3


def layout(tables: list[Table], links: list[Link], missing: list[str] | None = None) -> Layout:
    columns: dict[int, list[Table]] = {}
    for table in tables:
        columns.setdefault(column_of(table, links), []).append(table)
    # Inside a column, the most-referenced tables first (cards, users), then by name: the
    # tables most lines go to sit at the top, near the boxes that point at them.
    incoming = {(t.database, t.name): sum(1 for l in links if (l.to_database, l.to_table) == (t.database, t.name))
                for t in tables}
    boxes: dict[tuple[str, str], Box] = {}
    for number in range(4):
        y = TOP
        for table in sorted(columns.get(number, []), key=lambda t: (-incoming[(t.database, t.name)], t.name)):
            height = HEADER + len(table.columns) * ROW
            linked = frozenset(l.from_column for l in links if (l.from_database, l.from_table) == (table.database, table.name))
            boxes[(table.database, table.name)] = Box(table, MARGIN + number * (BOX_WIDTH + GAP_X), y, height, linked)
            y += height + GAP_Y
    lines = [line_for(boxes[(l.from_database, l.from_table)], boxes[(l.to_database, l.to_table)], l) for l in links]
    groups = []
    for database, note in DATABASE_NOTES.items():
        numbers = sorted({column_of(t, links) for t in tables if t.database == database})
        if numbers:
            x = MARGIN + numbers[0] * (BOX_WIDTH + GAP_X)
            groups.append(Group(database, note, x, (numbers[-1] - numbers[0]) * (BOX_WIDTH + GAP_X) + BOX_WIDTH))
    height = max((b.y + b.height for b in boxes.values()), default=TOP) + GAP_Y
    width = 2 * MARGIN + 4 * BOX_WIDTH + 3 * GAP_X
    return Layout(width, height, groups, list(boxes.values()), lines, missing or [])


def line_for(start: Box, end: Box, link: Link) -> Line:
    """A curve from the linking column's row to the linked column's row."""
    y1, y2 = start.row_y(link.from_column), end.row_y(link.to_column)
    if start.x == end.x:
        # Same column: a loop out of the side and back in. The rightmost column loops to the
        # right (nothing is there), the others to the left. Longer loops bulge further, so
        # loops into the same box don't sit on top of each other.
        right = start.x == MARGIN + 3 * (BOX_WIDTH + GAP_X)
        side = start.x + BOX_WIDTH if right else start.x
        bulge = min(MARGIN - 8, 18 + abs(y2 - y1) // 8) * (1 if right else -1)
        path = f"M{side},{y1} C{side + bulge},{y1} {side + bulge},{y2} {side},{y2}"
    else:
        rightwards = end.x > start.x
        x1 = start.x + BOX_WIDTH if rightwards else start.x
        x2 = end.x if rightwards else end.x + BOX_WIDTH
        middle = (x1 + x2) // 2
        path = f"M{x1},{y1} C{middle},{y1} {middle},{y2} {x2},{y2}"
    title = f"{link.from_table}.{link.from_column} → {link.to_table}.{link.to_column}"
    if not link.enforced:
        title += f" ({link.from_database} → {link.to_database}, checked by the code)"
    return Line(path, link.enforced, title)


def schema_layout(paths: DataPaths) -> Layout:
    return layout(*read_schema(paths))
