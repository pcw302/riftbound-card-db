"""Bulk add: turn a pasted list or a CSV file into cards (docs/bulk-add-plan.md).

Two steps, kept apart so the web page and the command line share them:

1. Reading: read_text() / read_csv() turn what was typed into `Line`s (quantity, finish,
   and whatever identifies the card: a name, a set code and number, a TCGplayer id).
2. Matching: match_lines() looks each line up in the catalog with the same CardMatcher
   that scanning uses, and says how sure it is (EXACT, CHECK or NOT_FOUND).

Nothing is saved here: the person checks the matches first.
"""

import csv
import io
import re
from dataclasses import dataclass

from riftbound_card_db.catalog.match import CardMatcher, printed_name
from riftbound_card_db.errors import PipelineError

MAX_LINES = 5_000
MAX_BYTES = 1_000_000
MAX_COPIES = 999  # per line; more is almost certainly a typo ("1000 Lunar Boon" for "1 000"?)
# How close a mistyped name must be to count as "Did you mean ...?". Stricter than OCR's
# 0.8: a typed name has no misread letters, so a looser match is more likely another card.
MIN_TYPED_NAME_SIMILARITY = 0.85

EXACT = "exact"  # one card, found by product id, code or full name
CHECK = "check"  # several printings, or a close name: the person picks
NOT_FOUND = "not found"

# "foil", "(foil)" or "*F*" anywhere on a line (deck-list sites write foils these ways).
FOIL_WORD = re.compile(r"\(foil\)|\*f\*|\bfoil\b", re.IGNORECASE)
# "3 Jinx", "3x Jinx" / "Jinx x3", "Jinx 3x".
LEADING_QUANTITY = re.compile(r"^(\d+)\s*x?\s+(.+)$", re.IGNORECASE)
TRAILING_QUANTITY = re.compile(r"^(.+?)\s+(?:x\s*(\d+)|(\d+)\s*x)$", re.IGNORECASE)
# A typed code: "OGN-202", "OGN 202/298", "ogn·202", "SFD T03", "ogn 7a". The "/298" is
# optional and ignored: the set and number already name the card.
TYPED_CODE = re.compile(
    r"^([a-z]{2,4})[\s\-·•.]*(\d{1,3}[a-z*]?|[a-z]{1,2}\d{1,3})(?:\s*/\s*\d{1,3})?$", re.IGNORECASE
)

# CSV headers we understand (lowercased) -> what they hold. The TCGplayer app's export
# uses "Quantity", "Name", "Set", "Card Number", "Printing" and "Product ID".
CSV_COLUMNS = {
    "quantity": "quantity", "qty": "quantity", "count": "quantity",
    "name": "name", "card name": "name",
    "set code": "set_code", "set": "set",
    "number": "number", "card number": "number", "collector number": "number",
    "printing": "finish", "finish": "finish", "foil": "finish",
    "product id": "tcgplayer_id", "tcgplayer id": "tcgplayer_id", "tcgplayer product id": "tcgplayer_id",
}
TRUE_WORDS = ("yes", "y", "true", "1")  # a "Foil" column often says yes/no


@dataclass(frozen=True)
class Line:
    """One card line of a list: how many, which finish, and what identifies the card."""

    number: int  # line number in the text or file, for messages
    text: str  # what was typed, shown on the preview
    quantity: int
    finish: str  # "normal" or "foil"
    query: str = ""  # a card name
    set_code: str = ""  # with card_number: a printed code like OGN-202
    card_number: str = ""
    tcgplayer_id: str = ""


@dataclass(frozen=True)
class Match:
    """A line and the cards it could be, best guess first."""

    line: Line
    card_ids: list[str]
    status: str  # EXACT, CHECK or NOT_FOUND
    how: str  # what matched: "product id", "code", "name", "close name" or ""

    @property
    def best_guess(self) -> str | None:
        """The card to add unless the person picks another; None = skip the line.

        A close name is only a suggestion ("Did you mean ...?"): a typo can just as well
        be another card, so it is never added without the person choosing it."""
        if not self.card_ids or self.how == "close name":
            return None
        return self.card_ids[0]


def check_size(data: str | bytes) -> None:
    size = len(data.encode("utf-8")) if isinstance(data, str) else len(data)
    if size > MAX_BYTES:
        raise PipelineError(
            f"The list is {size:,} bytes; at most {MAX_BYTES:,} can be added at once.",
            "Split it into smaller lists and add them one after another.",
        )


def check_line_count(count: int) -> None:
    if count > MAX_LINES:
        raise PipelineError(
            f"The list has {count:,} card lines; at most {MAX_LINES:,} can be added at once.",
            "Split it into smaller lists and add them one after another.",
        )


def check_quantity(quantity: int, number: int) -> None:
    if not 1 <= quantity <= MAX_COPIES:
        raise PipelineError(
            f"Line {number} asks for {quantity} copies.",
            f"Use a number from 1 to {MAX_COPIES} for each line.",
        )


def read_text(text: str) -> list[Line]:
    """Lines of a pasted list. Blank lines and "#" or "//" comments are skipped."""
    check_size(text)
    lines = []
    for number, raw in enumerate(text.splitlines(), start=1):
        stripped = raw.strip()
        if not stripped or stripped.startswith(("#", "//")):
            continue
        lines.append(read_line(stripped, number))
    check_line_count(len(lines))
    return lines


def read_line(text: str, number: int) -> Line:
    """One pasted line: "3x Jinx - Loose Cannon foil" -> 3 foil copies of that name."""
    finish = "foil" if FOIL_WORD.search(text) else "normal"
    rest = " ".join(FOIL_WORD.sub(" ", text).split())  # without the foil word, spaces tidied
    quantity = 1
    if leading := LEADING_QUANTITY.match(rest):
        quantity, rest = int(leading.group(1)), leading.group(2)
    elif trailing := TRAILING_QUANTITY.match(rest):
        quantity, rest = int(trailing.group(2) or trailing.group(3)), trailing.group(1)
    check_quantity(quantity, number)
    if code := TYPED_CODE.match(rest):
        return Line(number, text, quantity, finish, set_code=code.group(1).upper(), card_number=code.group(2))
    return Line(number, text, quantity, finish, query=rest)


def read_csv(data: bytes) -> tuple[list[Line], list[str]]:
    """Lines of a CSV file, and the headers that were ignored (shown on the preview)."""
    check_size(data)
    try:
        text = data.decode("utf-8-sig")  # "-sig" drops the byte-order mark Excel adds
    except UnicodeDecodeError:
        raise PipelineError(
            "The CSV file isn't UTF-8 text.",
            'Save it again as "CSV UTF-8" (Excel: File > Save As), or export it again from the app it came from.',
        ) from None
    reader = csv.DictReader(io.StringIO(text))
    headers = reader.fieldnames or []
    roles: dict[str, str] = {}  # role -> header, the first header for each role
    ignored: list[str] = []
    for header in headers:
        role = CSV_COLUMNS.get(header.strip().lower())
        if role is None:
            ignored.append(header)
        else:
            roles.setdefault(role, header)
    if not ({"name", "tcgplayer_id", "number"} & roles.keys()):
        raise PipelineError(
            f"No column says which card each row is (the columns are: {', '.join(headers) or 'none'}).",
            'Add a "Name" column, or "Set Code" and "Number", or a TCGplayer "Product ID".',
        )

    def cell(row: dict[str, str | None], role: str) -> str:
        return (row.get(roles[role]) or "").strip() if role in roles else ""

    lines = []
    for row in reader:
        if not any((value or "").strip() for value in row.values() if isinstance(value, str)):
            continue  # a blank row
        number = reader.line_num
        quantity_text = cell(row, "quantity")
        if quantity_text and not quantity_text.isdigit():
            raise PipelineError(f"Line {number} has quantity {quantity_text!r}.", f"Use a number from 1 to {MAX_COPIES}.")
        quantity = int(quantity_text) if quantity_text else 1
        check_quantity(quantity, number)
        finish_text = cell(row, "finish").lower()
        lines.append(Line(
            number=number,
            text=", ".join(cell(row, role) for role in ("name", "set_code", "set", "number") if cell(row, role)),
            quantity=quantity,
            finish="foil" if "foil" in finish_text or finish_text in TRUE_WORDS else "normal",
            query=cell(row, "name"),
            # "Set" is often the set's name ("Origins") rather than its code; then the code
            # lookup finds nothing and the name is used instead.
            set_code=(cell(row, "set_code") or cell(row, "set")).upper(),
            card_number=cell(row, "number").split("/")[0].strip(),  # "251/298" -> "251"
            tcgplayer_id=cell(row, "tcgplayer_id"),
        ))
    check_line_count(len(lines))
    return lines, ignored


def match_lines(lines: list[Line], matcher: CardMatcher) -> list[Match]:
    return [match_line(line, matcher) for line in lines]


def match_line(line: Line, matcher: CardMatcher) -> Match:
    """The most reliable clue first: product id, then code, then name, then a close name."""

    def found(card_ids: list[str], how: str) -> Match:
        return Match(line, card_ids, EXACT if len(card_ids) == 1 else CHECK, how)

    if line.tcgplayer_id and (card_ids := matcher.cards_for_tcgplayer_id(line.tcgplayer_id)):
        return found(card_ids, "product id")
    if line.set_code and line.card_number and (card_ids := matcher.cards_for_set_number(line.set_code, line.card_number)):
        return found(card_ids, "code")
    if line.query:
        # A name with its printing tag, "Jinx - Loose Cannon (Metal)", means that printing;
        # without one (or with a tag we don't know) it could be any printing of the name.
        tagged = matcher.cards_for_full_name(line.query) if " (" in line.query else []
        if card_ids := tagged or matcher.cards_for_printed_name(printed_name(line.query)):
            return found(card_ids, "name")
        if card_ids := matcher.close_printed_names(printed_name(line.query), MIN_TYPED_NAME_SIMILARITY):
            return Match(line, card_ids, CHECK, "close name")  # never added without a look
    return Match(line, [], NOT_FOUND, "")
