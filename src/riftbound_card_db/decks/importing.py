"""Import a deck from whatever was pasted: a deck code, a deck link, or a decklist.

    "CMAAAAAA..."                              a deck code (decks/code.py)
    "https://piltoverarchive.com/decks/view/…" a link: its deck code is read (decks/links.py)
    "Legend:\n1 Jinx, Loose Cannon\n…"          a list, with or without headers, or a
                                               Tabletop Simulator line (decks/text.py)

Which one it is follows from the text itself, so the page has one box, like the other deck
sites' "paste a deck code or list" (docs/deck-import-plan.md).
"""

from dataclasses import dataclass

from riftbound_card_db.catalog.match import CardMatcher
from riftbound_card_db.decks.cards import DeckCatalog
from riftbound_card_db.decks.code import deck_from_code, looks_like_code
from riftbound_card_db.decks.links import Fetch, code_from_link, download, looks_like_link
from riftbound_card_db.decks.text import import_text

CODE, LINK, LIST = "deck code", "deck link", "decklist"


@dataclass(frozen=True)
class Imported:
    cards: dict[str, dict[str, int]]  # {section: {card id: copies}}, as decks.create_deck takes
    source: str  # CODE, LINK or LIST: what the text was read as


def read_deck(text: str, matcher: CardMatcher, catalog: DeckCatalog, fetch: Fetch = download) -> Imported:
    """The deck in pasted text. Anything wrong is a PipelineError naming every problem."""
    if looks_like_link(text):
        return Imported(deck_from_code(code_from_link(text, fetch), matcher, catalog), LINK)
    if looks_like_code(text):
        return Imported(deck_from_code(text, matcher, catalog), CODE)
    return Imported(import_text(text, matcher, catalog), LIST)
