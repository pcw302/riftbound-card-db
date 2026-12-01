"""Decklists as text: export a deck, and import one pasted from another site.

The format is the one Riot's "Top Decks" articles and most deck sites use: a header per part
of the deck, then "quantity name" lines:

    Legend:
    1 Jinx - Loose Cannon
    Champion:
    1 Jinx - Rebel
    Main Deck:
    3 Fury Brawler
    Battlefields:
    1 Battlefield One
    Runes:
    6 Fury Rune
    Sideboard:
    2 Chaos Trick

Importing is forgiving about the headers (any capitals, colon or not, "MainDeck", "Rune Deck"
…) and doesn't need them: a line without one goes where its card type says (a rune into the
runes). Each line is read and matched exactly like bulk add (collection/bulk.py), which
already understands "3x Name", "Name x3" and set codes like "OGN-202". A line that isn't an
exact card stops the whole import, with every such line listed, so a deck is never saved
missing cards nobody noticed.

Tabletop Simulator lists (from Piltover Archive's TTS export) are also read: one line of card
codes, one per copy, each with a "-1" ending: "OGN-265-1 OGN-246-1 OGN-246-1".
"""

import re


from riftbound_card_db.catalog.match import CardMatcher
from riftbound_card_db.collection import bulk
from riftbound_card_db.decks.cards import DeckCatalog
from riftbound_card_db.decks.rules import SECTIONS, DeckList, champion_tags, default_section, has_tag
from riftbound_card_db.errors import PipelineError

EXPORT_HEADERS = {
    "legend": "Legend", "champion": "Champion", "main": "Main Deck",
    "battlefield": "Battlefields", "rune": "Runes", "sideboard": "Sideboard",
}
# Headers we accept on import, letters only and lowercase -> section.
IMPORT_HEADERS = {
    "legend": "legend", "champion": "champion", "chosenchampion": "champion",
    "main": "main", "maindeck": "main", "deck": "main",
    "battlefield": "battlefield", "battlefields": "battlefield",
    "rune": "rune", "runes": "rune", "runedeck": "rune",
    "sideboard": "sideboard", "side": "sideboard",
}
SHOWN_PROBLEMS = 10  # bad lines listed in the message; more are counted
# One copy in a Tabletop Simulator list: set, number (R01 rune, SP1 special), variant, "-1".
TTS_CARD = re.compile(r"^([a-z]{3})-((?:r|sp)?\d{1,3})([ab*s]?)-\d+$", re.IGNORECASE)


def tts_lines(text: str, number: int) -> list[bulk.Line] | None:
    """A Tabletop Simulator line as one bulk.Line per card code, or None if it isn't one."""
    words = text.split()
    found = [TTS_CARD.match(word) for word in words]
    if not words or not all(found):
        return None
    counts: dict[tuple[str, str], int] = {}
    for match in found:
        assert match is not None
        variant = "*" if match.group(3).lower() == "s" else match.group(3).lower()  # "s" = our signed "*"
        key = (match.group(1).upper(), match.group(2) + variant)
        counts[key] = counts.get(key, 0) + 1
    return [bulk.Line(number, f"{set_code}-{card_number}", copies, "normal", set_code=set_code, card_number=card_number)
            for (set_code, card_number), copies in counts.items()]


def export_text(deck: DeckList, catalog: DeckCatalog) -> str:
    """The deck as text, by decklist name: two printings of a card become one line."""
    blocks = []
    for section in SECTIONS:
        by_name: dict[str, int] = {}
        for card_id, copies in deck.get(section, {}).items():
            card = catalog.cards.get(card_id)
            if card is not None:  # a card removed from the catalog can't be named
                by_name[card.name] = by_name.get(card.name, 0) + copies
        if by_name:
            lines = [f"{copies} {name}" for name, copies in sorted(by_name.items(), key=lambda item: item[0].casefold())]
            blocks.append("\n".join([f"{EXPORT_HEADERS[section]}:", *lines]))
    return "\n\n".join(blocks) + "\n"


def header_section(text: str) -> str | None:
    """The section a header line starts ("Main Deck:" -> "main"), or None for a card line."""
    if not text.endswith(":") and text[:1].isdigit():
        return None  # "3 Runes of Power" is a card line even if its name were a header word
    key = "".join(ch for ch in text.lower() if ch.isalpha())
    return IMPORT_HEADERS.get(key)


def import_text(text: str, matcher: CardMatcher, catalog: DeckCatalog) -> dict[str, dict[str, int]]:
    """{section: {card id: copies}} for a pasted decklist. Refuses (PipelineError) a list with
    no cards, or any line that isn't exactly one card name or code."""
    bulk.check_size(text)
    section: str | None = None  # None until a header is seen: then each card's type decides
    lines: list[tuple[str | None, bulk.Line]] = []
    for number, raw in enumerate(text.splitlines(), start=1):
        stripped = raw.strip()
        if not stripped or stripped.startswith(("#", "//")):
            continue
        header = header_section(stripped)
        if header is not None:
            section = header
            continue
        if (codes := tts_lines(stripped, number)) is not None:
            lines += [(section, line) for line in codes]
            continue
        lines.append((section, bulk.read_line(stripped, number)))
    bulk.check_line_count(len(lines))
    if not lines:
        raise PipelineError("The list has no cards in it.", 'Paste one card per line, like "3 Jinx - Rebel".')

    matches = bulk.match_lines([line for _, line in lines], matcher)
    bad = [m for m in matches if m.best_guess is None]
    if bad:
        described = []
        for m in bad[:SHOWN_PROBLEMS]:
            guess = ""
            if m.how == "close name":
                names = sorted({catalog.cards[i].name for i in m.card_ids if i in catalog.cards})
                guess = f" (did you mean {' or '.join(names)}?)" if names else ""
            described.append(f"line {m.line.number} “{m.line.text}”{guess}")
        more = f", and {len(bad) - SHOWN_PROBLEMS} more" if len(bad) > SHOWN_PROBLEMS else ""
        raise PipelineError(
            f"{len(bad)} line(s) didn't match a card: {'; '.join(described)}{more}.",
            "Fix the spelling (copy the name from the Cards page), or write the set code, like OGN-202.",
        )

    deck: dict[str, dict[str, int]] = {}
    for (given, line), match in zip(lines, matches):
        card_id = match.best_guess
        assert card_id is not None  # lines without one were refused above
        card = catalog.cards[card_id]
        target = given or default_section(card)
        # Under a "Main Deck:" header a Legend or rune can only be a mistake in the list's
        # headers; put it where it belongs rather than refuse the whole list.
        if target in ("main", "sideboard", "champion") and card.type in ("Legend", "Rune", "Battlefield"):
            target = default_section(card)
        rows = deck.setdefault(target, {})
        rows[card_id] = rows.get(card_id, 0) + line.quantity
    choose_champion(deck, catalog)
    return deck


def choose_champion(deck: dict[str, dict[str, int]], catalog: DeckCatalog) -> None:
    """Lists without a "Champion:" header count the Chosen Champion in the main deck. Then one
    copy of the first main-deck Champion unit with the Legend's tag becomes the Chosen
    Champion, so the main deck still adds up to 40 with it."""
    if deck.get("champion") or len(deck.get("legend", {})) != 1:
        return
    legend = catalog.cards[next(iter(deck["legend"]))]
    tags = champion_tags(legend, catalog.champion_names)
    main = deck.get("main", {})
    for card_id in list(main):
        card = catalog.cards[card_id]
        if card.type == "Unit" and card.supertype == "Champion" and has_tag(card, tags):
            deck["champion"] = {card_id: 1}
            main[card_id] -= 1
            if main[card_id] == 0:
                del main[card_id]
            return
