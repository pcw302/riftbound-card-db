"""Saved decks in collection.db: create, change, copy, delete and list them.

Who may do what (docs/deck-builder-plan.md, decisions 5 and 6):

- **The owner** sees and changes their deck.
- **Anyone signed in** sees a *public* deck and can copy it into their own decks.
- Nobody else sees a private deck: it gets the same NotFound as a deck that doesn't exist,
  so deck numbers reveal nothing.

A deck may be saved while it breaks the rules (half-built); decks/rules.py says what's wrong.
The lines of an import that couldn't be read are kept with the deck (`saved_deck_problems`,
set_problems / deck_problems) until the owner fixes or drops them.
What is refused here is what can never make sense: an unknown card id, a card in a section that
can't take its type (a rune in the main deck), or more than MAX_ROW_COPIES of a card in a section.
"""

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, field

from riftbound_card_db.catalog.lookup import placeholders
from riftbound_card_db.collection import db
from riftbound_card_db.decks.cards import DeckCatalog
from riftbound_card_db.decks.rules import SECTION_LABELS, SECTION_TYPES, SECTIONS, DeckList
from riftbound_card_db.decks.text import ImportProblem
from riftbound_card_db.errors import NotFound, PermissionDenied, PipelineError

NAME_LIMIT = 60
DESCRIPTION_LIMIT = 2000
# Copies of one card in one section. 12 is a whole rune deck of one rune; any other section
# allows 3 at most by the rules, but a half-built deck may go over, and check_deck says so.
MAX_ROW_COPIES = 12
NO_DECK_FIX = "Open the deck from your Decks page."
SINGLE_SECTIONS = ("legend", "champion")  # one card each: choosing another replaces it


@dataclass
class SavedDeck:
    id: int
    owner_id: int
    owner_name: str
    name: str
    description: str
    public: bool
    created_at: str
    updated_at: str
    cards: dict[str, dict[str, int]] = field(default_factory=dict)  # {section: {card id: copies}}

    def card_ids(self) -> list[str]:
        return sorted({card_id for section in self.cards.values() for card_id in section})


def check_name(name: str) -> str:
    """The deck name, trimmed; an empty or too long one is refused."""
    name = " ".join(name.split())
    if not name:
        raise PipelineError("A deck needs a name.", "Type a name for the deck.")
    if len(name) > NAME_LIMIT:
        raise PipelineError(f"Deck names can be at most {NAME_LIMIT} characters.", "Choose a shorter name.")
    return name


def check_cards(cards: DeckList, catalog: DeckCatalog) -> None:
    """Refuse a card id the catalog doesn't have, a card in a section that can't take its
    type, and a quantity outside 1..MAX_ROW_COPIES."""
    for section, rows in cards.items():
        if section not in SECTIONS:
            raise PipelineError(f"Unknown deck section {section!r}.", f"Use one of: {', '.join(SECTIONS)}.")
        for card_id, quantity in rows.items():
            card = catalog.cards.get(card_id)
            if card is None:
                raise PipelineError(f"The card {card_id!r} is not in the card catalog.",
                                    "Choose cards from the deck builder's search. If the catalog changed, run `update`.")
            if card.type not in SECTION_TYPES[section]:
                raise PipelineError(f"{card.name} is a {card.type}; it can't go in the {SECTION_LABELS[section].lower()}.",
                                    _where_it_goes(card.type))
            if not 1 <= quantity <= MAX_ROW_COPIES:
                raise PipelineError(f"{quantity} copies of {card.name} in the {SECTION_LABELS[section].lower()}.",
                                    f"Use 1 to {MAX_ROW_COPIES} copies.")


WHERE_IT_GOES = {
    "Legend": "A Legend goes in the Legend slot (Set as Legend), or with Neeko in the deck, the extra Legends.",
    "Rune": "Runes go in the rune deck.",
    "Battlefield": "Battlefields go in the battlefields.",
    "Unit": "Units go in the main deck, the sideboard or (a champion) the Chosen Champion slot.",
    "Spell": "Spells go in the main deck or the sideboard.",
    "Gear": "Gear goes in the main deck or the sideboard.",
}


def _where_it_goes(card_type: str) -> str:
    return WHERE_IT_GOES.get(card_type, "Choose another card.")


def _touch(con: sqlite3.Connection, deck_id: int) -> None:
    con.execute("UPDATE saved_decks SET updated_at = ? WHERE id = ?", (db.now(), deck_id))


def _insert_cards(con: sqlite3.Connection, deck_id: int, cards: DeckList) -> None:
    con.executemany(
        "INSERT INTO saved_deck_cards (deck_id, section, card_id, quantity) VALUES (?, ?, ?, ?)",
        [(deck_id, section, card_id, n) for section, rows in cards.items() for card_id, n in rows.items() if n > 0],
    )


def create_deck(
    con: sqlite3.Connection, user_id: int, name: str, catalog: DeckCatalog,
    cards: DeckList | None = None, description: str = "",
) -> int:
    """Save a new private deck for user_id and return its id."""
    name = check_name(name)
    check_description(description)
    cards = cards or {}
    check_cards(cards, catalog)
    with con:
        stamp = db.now()
        cursor = con.execute(
            "INSERT INTO saved_decks (user_id, name, description, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
            (user_id, name, description, stamp, stamp),
        )
        deck_id = cursor.lastrowid
        assert deck_id is not None  # always set after an INSERT
        _insert_cards(con, deck_id, cards)
    return deck_id


def check_description(description: str) -> None:
    if len(description) > DESCRIPTION_LIMIT:
        raise PipelineError(f"Descriptions can be at most {DESCRIPTION_LIMIT:,} characters.", "Shorten the description.")


def _read_decks(con: sqlite3.Connection, where: str, values: tuple[object, ...]) -> list[SavedDeck]:
    """Decks matching `where` (fixed SQL text from this module only), newest change first."""
    rows = con.execute(
        "SELECT d.id, d.user_id, u.name, d.name, d.description, d.public, d.created_at, d.updated_at "
        f"FROM saved_decks d JOIN users u ON u.id = d.user_id WHERE {where} ORDER BY d.updated_at DESC, d.id DESC",
        values,
    ).fetchall()
    decks = {row[0]: SavedDeck(row[0], row[1], row[2], row[3], row[4], bool(row[5]), row[6], row[7]) for row in rows}
    if decks:
        found = con.execute(
            "SELECT deck_id, section, card_id, quantity FROM saved_deck_cards "
            f"WHERE deck_id IN ({placeholders(len(decks))}) ORDER BY deck_id, section, card_id",
            list(decks),
        )
        for deck_id, section, card_id, quantity in found:
            decks[deck_id].cards.setdefault(section, {})[card_id] = quantity
    return list(decks.values())


def get_deck(con: sqlite3.Connection, viewer_id: int, deck_id: int) -> SavedDeck:
    """A deck the viewer may see: their own, or anyone's public deck."""
    found = _read_decks(con, "d.id = ? AND (d.user_id = ? OR d.public = 1)", (deck_id, viewer_id))
    if not found:
        raise NotFound(f"There is no deck {deck_id}.", NO_DECK_FIX)
    return found[0]


def _own_deck(con: sqlite3.Connection, viewer_id: int, deck_id: int) -> SavedDeck:
    """A deck the viewer may change: only their own. Someone else's public deck is refused
    (it can be copied instead); a private one is NotFound, as in get_deck."""
    deck = get_deck(con, viewer_id, deck_id)
    if deck.owner_id != viewer_id:
        raise PermissionDenied(f"{deck.name} is {deck.owner_name}'s deck; only they can change it.",
                               "Copy it to your own decks, then change the copy.")
    return deck


def change_copies(
    con: sqlite3.Connection, viewer_id: int, deck_id: int, section: str, card_id: str, change: int,
    catalog: DeckCatalog,
) -> int:
    """Add (change > 0) or remove (change < 0) copies of a card in one section; at 0 the row
    goes. Returns the new count. In the Legend or Chosen Champion section, adding a card
    replaces the one there (set_single)."""
    if section in SINGLE_SECTIONS and change > 0:
        set_single(con, viewer_id, deck_id, section, card_id, catalog)
        return 1
    deck = _own_deck(con, viewer_id, deck_id)
    new = deck.cards.get(section, {}).get(card_id, 0) + change
    if section == "extra_legend" and new > 1:
        raise PipelineError(f"{catalog.cards[card_id].name if card_id in catalog.cards else card_id} "
                            "is already one of the extra Legends.", "Each extra Legend must be a different card.")
    if new > 0:
        check_cards({section: {card_id: new}}, catalog)
    with con:
        con.execute("DELETE FROM saved_deck_cards WHERE deck_id = ? AND section = ? AND card_id = ?",
                    (deck_id, section, card_id))
        if new > 0:
            _insert_cards(con, deck_id, {section: {card_id: new}})
        _touch(con, deck_id)
    return max(new, 0)


def set_single(con: sqlite3.Connection, viewer_id: int, deck_id: int, section: str, card_id: str,
               catalog: DeckCatalog) -> None:
    """Make card_id the deck's Legend or Chosen Champion, replacing the one there."""
    if section not in SINGLE_SECTIONS:
        raise PipelineError(f"Only the {' and '.join(SINGLE_SECTIONS)} hold a single card.", "Use + and − instead.")
    check_cards({section: {card_id: 1}}, catalog)
    _own_deck(con, viewer_id, deck_id)
    with con:
        con.execute("DELETE FROM saved_deck_cards WHERE deck_id = ? AND section = ?", (deck_id, section))
        _insert_cards(con, deck_id, {section: {card_id: 1}})
        _touch(con, deck_id)


def replace_cards(con: sqlite3.Connection, viewer_id: int, deck_id: int, cards: DeckList, catalog: DeckCatalog) -> None:
    """Replace every card of the deck in one go (importing a list, splitting runes)."""
    check_cards(cards, catalog)
    _own_deck(con, viewer_id, deck_id)
    with con:
        con.execute("DELETE FROM saved_deck_cards WHERE deck_id = ?", (deck_id,))
        _insert_cards(con, deck_id, cards)
        _touch(con, deck_id)


def replace_section(con: sqlite3.Connection, viewer_id: int, deck_id: int, section: str, rows: Mapping[str, int],
                    catalog: DeckCatalog) -> None:
    """Replace one section's cards (the rune split), keeping the others."""
    deck = _own_deck(con, viewer_id, deck_id)
    replace_cards(con, viewer_id, deck_id, {**deck.cards, section: dict(rows)}, catalog)


def update_details(con: sqlite3.Connection, viewer_id: int, deck_id: int, name: str, description: str,
                   public: bool) -> None:
    name = check_name(name)
    check_description(description)
    _own_deck(con, viewer_id, deck_id)
    with con:
        con.execute("UPDATE saved_decks SET name = ?, description = ?, public = ?, updated_at = ? WHERE id = ?",
                    (name, description, int(public), db.now(), deck_id))


def copy_deck(con: sqlite3.Connection, viewer_id: int, deck_id: int, catalog: DeckCatalog) -> int:
    """Copy a deck the viewer can see into their own (private) decks; returns the copy's id.
    Cards the catalog no longer has are left out of the copy."""
    deck = get_deck(con, viewer_id, deck_id)
    cards = {section: {i: n for i, n in rows.items() if i in catalog.cards} for section, rows in deck.cards.items()}
    name = f"{deck.name} (copy)"
    if len(name) > NAME_LIMIT:
        name = deck.name[:NAME_LIMIT - len(" (copy)")].rstrip() + " (copy)"
    return create_deck(con, viewer_id, name, catalog, cards, deck.description)


def delete_deck(con: sqlite3.Connection, viewer_id: int, deck_id: int) -> None:
    _own_deck(con, viewer_id, deck_id)
    with con:
        con.execute("DELETE FROM saved_deck_cards WHERE deck_id = ?", (deck_id,))
        con.execute("DELETE FROM saved_deck_problems WHERE deck_id = ?", (deck_id,))
        con.execute("DELETE FROM saved_decks WHERE id = ?", (deck_id,))


def my_decks(con: sqlite3.Connection, user_id: int) -> list[SavedDeck]:
    """The user's own decks, public and private, most recently changed first."""
    return _read_decks(con, "d.user_id = ?", (user_id,))


def community_decks(con: sqlite3.Connection, user_id: int, limit: int = 200) -> list[SavedDeck]:
    """Other players' public decks, most recently changed first (at most `limit`)."""
    return _read_decks(con, "d.public = 1 AND d.user_id <> ? AND d.id IN "
                            "(SELECT id FROM saved_decks WHERE public = 1 AND user_id <> ? "
                            "ORDER BY updated_at DESC, id DESC LIMIT ?)",
                       (user_id, user_id, limit))


def add_cards(con: sqlite3.Connection, viewer_id: int, deck_id: int, cards: DeckList, catalog: DeckCatalog) -> None:
    """Add cards to what the deck has (fixed import lines): copies add up per section."""
    deck = _own_deck(con, viewer_id, deck_id)
    merged = {section: dict(rows) for section, rows in deck.cards.items()}
    for section, rows in cards.items():
        target = merged.setdefault(section, {})
        for card_id, copies in rows.items():
            target[card_id] = target.get(card_id, 0) + copies
    replace_cards(con, viewer_id, deck_id, merged, catalog)


MAX_PROBLEMS = 200  # kept per deck; an import has at most bulk's 5,000 lines, but nobody fixes that many


def set_problems(con: sqlite3.Connection, viewer_id: int, deck_id: int, problems: list[ImportProblem]) -> None:
    """Replace the deck's import lines still to fix (an empty list clears them). Owner only."""
    _own_deck(con, viewer_id, deck_id)
    with con:
        con.execute("DELETE FROM saved_deck_problems WHERE deck_id = ?", (deck_id,))
        con.executemany(
            "INSERT INTO saved_deck_problems (deck_id, position, section, line, message) VALUES (?, ?, ?, ?, ?)",
            [(deck_id, n, p.section if p.section in SECTIONS else None, p.line[:500], p.message[:1000])
             for n, p in enumerate(problems[:MAX_PROBLEMS])],
        )


def deck_problems(con: sqlite3.Connection, viewer_id: int, deck_id: int) -> list[ImportProblem]:
    """The deck's import lines still to fix, in order. Only the owner sees them."""
    _own_deck(con, viewer_id, deck_id)
    return [ImportProblem(section, line, message) for section, line, message in con.execute(
        "SELECT section, line, message FROM saved_deck_problems WHERE deck_id = ? ORDER BY position", (deck_id,))]
