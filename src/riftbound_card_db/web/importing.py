"""Bulk add in the web app: lists waiting for review (docs/bulk-add-plan.md).

Like a scan, adding a list takes two requests: the upload (read and match every line,
collection/bulk.py) and the preview (the person checks the matches and adds them). In
between, the list is kept in data/pending_imports/<token>/import.json, for the same
reasons as scans (web/scanning.py): it survives a restart, and only the confirmed list
reaches collection.db, through db.save_import.
"""

import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from riftbound_card_db.catalog.images import image_file_name
from riftbound_card_db.catalog.lookup import CardInfo, card_details
from riftbound_card_db.catalog.prices import CardPrice
from riftbound_card_db.collection.bulk import CHECK, EXACT, NOT_FOUND, Match
from riftbound_card_db.files import read_json_object
from riftbound_card_db.web.pending import PendingFolders

# Up to this many exact matches are shown open; more are folded away behind "Show all",
# so a 300-line list opens on the few lines that need a look.
SHOW_EXACT_UP_TO = 10


def pending_imports(pending_dir: Path) -> PendingFolders:
    """The folders of lists waiting for review (data/pending_imports/)."""
    return PendingFolders(pending_dir, "list", "It was already added, or it is more than a day old. Add the list again.")


@dataclass
class PendingRow:
    line: int  # line number in the pasted text or file
    text: str  # what was typed
    quantity: int
    finish: str  # 'normal' or 'foil'
    status: str  # EXACT, CHECK or NOT_FOUND, as matched (choosing another card doesn't change it)
    how: str  # what matched: "code", "name", "close name" ...
    options: list[str]  # card ids to choose from: the matches, then search results
    choice: str | None  # the card id to add; None = skip this line
    search: str = ""  # the last name searched for this line


@dataclass
class PendingImport:
    token: str
    user_id: int  # who added the list
    owner_id: int  # whose collection the cards go to
    source: str  # 'text' or 'csv' (db.IMPORT_SOURCES)
    created_at: float
    ignored: list[str] = field(default_factory=list)  # CSV columns we didn't use
    rows: list[PendingRow] = field(default_factory=list)


def start_import(
    pending_dir: Path, user_id: int, owner_id: int, source: str, matches: list[Match], ignored: list[str]
) -> PendingImport:
    """Keep a matched list for review and return it (its token is the preview's address)."""
    token, _ = pending_imports(pending_dir).create()
    rows = [
        PendingRow(m.line.number, m.line.text, m.line.quantity, m.line.finish, m.status, m.how, m.card_ids, m.best_guess)
        for m in matches
    ]
    pending = PendingImport(token, user_id, owner_id, source, time.time(), ignored, rows)
    save_import(pending_dir, pending)
    return pending


def save_import(pending_dir: Path, pending: PendingImport) -> None:
    path = pending_dir / pending.token / "import.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(asdict(pending)), encoding="utf-8")
    tmp.replace(path)  # never leaves a half-written file (and marks the folder as in use)


def load_import(pending_dir: Path, token: str, user_id: int) -> PendingImport:
    """The list waiting for review, if user_id started it; NotFound otherwise (as for scans)."""
    pending = pending_imports(pending_dir)
    path = pending.folder(token) / "import.json"
    if not path.is_file():
        raise pending.not_found()
    data = read_json_object(path, ("token", "user_id", "owner_id", "source", "created_at", "ignored", "rows"),
                            "Add the list again.")
    loaded = PendingImport(**{**data, "rows": [PendingRow(**row) for row in data["rows"]]})
    pending.check_user(loaded.user_id, user_id)
    return loaded


def finish_import(pending_dir: Path, pending: PendingImport) -> None:
    pending_imports(pending_dir).remove(pending.token)


def copies(pending: PendingImport) -> dict[tuple[str, str], int]:
    """{(card id, finish): copies} for every line not skipped; lines naming the same card add up."""
    total: dict[tuple[str, str], int] = {}
    for row in pending.rows:
        if row.choice is not None:
            total[(row.choice, row.finish)] = total.get((row.choice, row.finish), 0) + row.quantity
    return total


@dataclass(frozen=True)
class PreviewRow:
    number: int  # position in the list, 1 = first line; the form's field names use it
    pending: PendingRow
    options: list[CardInfo]
    image: str | None  # the chosen card's picture in data/images/, if downloaded


@dataclass(frozen=True)
class Preview:
    problems: list[PreviewRow]  # lines to check or not found, shown first
    exact: list[PreviewRow]
    counts: dict[str, int]  # {EXACT: n, CHECK: n, NOT_FOUND: n}
    copies: int  # copies that "Add" would add now
    value: float | None  # their estimated value; None = no prices at all

    @property
    def fold_exact(self) -> bool:
        return len(self.exact) > SHOW_EXACT_UP_TO


def preview(pending: PendingImport, catalog_db: Path, images_dir: Path, prices: dict[str, CardPrice]) -> Preview:
    """What the preview page shows: every line with its choices, problems first."""
    details = card_details(catalog_db, [card_id for row in pending.rows for card_id in row.options])
    problems: list[PreviewRow] = []
    exact: list[PreviewRow] = []
    for number, row in enumerate(pending.rows, start=1):
        chosen = details.get(row.choice) if row.choice else None
        image = image_file_name(chosen.image_url) if chosen else None
        shown = PreviewRow(
            number, row,
            [details[card_id] for card_id in row.options if card_id in details],  # skips cards removed since
            image if image and (images_dir / image).is_file() else None,
        )
        (exact if row.status == EXACT else problems).append(shown)
    counts = {status: sum(1 for row in pending.rows if row.status == status) for status in (EXACT, CHECK, NOT_FOUND)}
    value = 0.0
    priced = False
    for (card_id, finish), quantity in copies(pending).items():
        price = prices[card_id].for_finish(finish) if card_id in prices else None
        if price is not None:
            value += price * quantity
            priced = True
    return Preview(problems, exact, counts, sum(copies(pending).values()), value if priced else None)
