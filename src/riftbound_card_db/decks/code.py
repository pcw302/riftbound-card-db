"""Deck codes: the short strings deck sites use to share a deck ("CMAAAAAA...").

The format is Piltover Archive's (npm `@piltoverarchive/riftbound-deck-codes` 1.5.0, Apache
2.0, itself adapted from Riot's Legends of Runeterra deck codes); most Riftbound deck sites
read and write it. This is our own Python version of its decoder and encoder, written from
that library's source (docs/deck-import-plan.md has the details):

    base32 (RFC 4648 letters, no padding) of bytes:
    [format 1 << 4 | version]            version 1-6
    [prefix bit]                         version 5+ only: 1 = every card number has a flag byte
    main deck, then sideboard:
      v1-v4: for each copy count from 12 (sideboard: 3) down to 1:
               [number of groups] then per group: [cards] [set] [variant] [card numbers...]
      v5+:   [number of counts] then per count: [count] [number of groups] [groups as above]
    [0 or 1] then the Chosen Champion    version 3+
    [n] then n additional Legends         version 6+ (a Neeko deck); we refuse these

Numbers are unsigned LEB128 varints (7 bits a byte, low bits first); set and variant are
single bytes. A card number's flag byte (v4, and v5+ with the prefix bit) is 0 = plain
"007", 1 = rune "R01", 2 = special "SP1".

A code holds card *codes* ("OGN-007a"), not sections: the Legend, runes and battlefields
ride in the main deck, which is why `deck_from_code` sorts cards by type, and the Chosen
Champion is also counted there (checked on a real Piltover Archive deck: its main deck of
40 includes the champion's one copy).
"""

import re
from dataclasses import dataclass

from riftbound_card_db.catalog.match import CardMatcher
from riftbound_card_db.decks.cards import DeckCatalog
from riftbound_card_db.decks.rules import DeckList, default_section
from riftbound_card_db.errors import PipelineError

FORMAT = 1
NEWEST_VERSION = 6  # the newest version we can read; we write 3, 4 or 5 like the library
ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
# The library's tables. A set it doesn't list (promos: OPP, PR, JDG) can't be in a code.
SET_NUMBERS = {"OGN": 0, "OGS": 1, "ARC": 2, "SFD": 3, "UNL": 4, "VEN": 5, "RAD": 6}
VARIANTS = {"": 0, "a": 1, "*": 2, "b": 3}  # "*" = signed, as our catalog writes it (the library: "s")
NORMAL, RUNE, SPECIAL = 0, 1, 2  # card-number flag bytes
MAX_MAIN_COUNT, MAX_SIDE_COUNT = 12, 3  # the v1-v4 count walk
MIN_CODE_LENGTH = 20  # the shortest real deck (a Legend and a few cards) is longer

BAD_CODE_FIX = "Copy the deck code again from the site (all of it), or paste the decklist as text instead."


@dataclass(frozen=True)
class CodedDeck:
    """What a code holds: card codes like "OGN-007a" with their copies."""
    main: dict[str, int]  # Legend, Chosen Champion, main deck, runes and battlefields together
    sideboard: dict[str, int]
    champion: str | None
    version: int


# --- Bytes -------------------------------------------------------------------------------------


def base32_decode(text: str) -> bytes:
    out = bytearray()
    buffer = bits = 0
    for char in text.upper():
        value = ALPHABET.find(char)
        if value < 0:
            raise PipelineError(f"A deck code can't contain “{char}”.", BAD_CODE_FIX)
        buffer = (buffer << 5 | value) & 0xFFFF  # only the last few bits are ever needed
        bits += 5
        if bits >= 8:
            bits -= 8
            out.append(buffer >> bits & 0xFF)
    return bytes(out)  # leftover bits (< 8) are padding


def base32_encode(data: bytes) -> str:
    out = []
    buffer = bits = 0
    for byte in data:
        buffer = (buffer << 8 | byte) & 0xFFFF
        bits += 8
        while bits >= 5:
            bits -= 5
            out.append(ALPHABET[buffer >> bits & 0x1F])
    if bits:
        out.append(ALPHABET[buffer << (5 - bits) & 0x1F])
    return "".join(out)


def varint(value: int) -> bytes:
    out = bytearray()
    while True:
        low = value & 0x7F
        value >>= 7
        if value:
            out.append(low | 0x80)
        else:
            out.append(low)
            return bytes(out)


class Reader:
    """Reads a code's bytes front to back; running out is a damaged (cut-off) code."""

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.at = 0

    def byte(self) -> int:
        if self.at >= len(self.data):
            raise PipelineError("The deck code is cut off.", BAD_CODE_FIX)
        self.at += 1
        return self.data[self.at - 1]

    def varint(self) -> int:
        result = shift = 0
        while True:
            byte = self.byte()
            result |= (byte & 0x7F) << shift
            if not byte & 0x80:
                return result
            shift += 7
            if shift > 28:
                raise PipelineError("The deck code has a number that is far too big.", BAD_CODE_FIX)


# --- Decoding ----------------------------------------------------------------------------------


def card_code(reader: Reader, flagged: bool, set_number: int, variant: int) -> str:
    sets = {number: code for code, number in SET_NUMBERS.items()}
    variants = {number: suffix for suffix, number in VARIANTS.items()}
    if set_number not in sets:
        raise PipelineError(f"The deck code has a set this app doesn't know (number {set_number}).",
                            "The code may be from a newer set than our card list: run `update`, or paste the list as text.")
    if variant not in variants:
        raise PipelineError(f"The deck code has a card version this app doesn't know (number {variant}).", BAD_CODE_FIX)
    flag = reader.byte() if flagged else NORMAL
    number = reader.varint()
    if flag == RUNE:
        text = f"R{number:02d}"
    elif flag == SPECIAL:
        text = f"SP{number}"
    elif flag == NORMAL:
        text = f"{number:03d}"
    else:
        raise PipelineError(f"The deck code has an unknown card-number kind ({flag}).", BAD_CODE_FIX)
    return f"{sets[set_number]}-{text}{variants[variant]}"


def read_groups(reader: Reader, count: int, flagged: bool, into: dict[str, int]) -> None:
    for _ in range(reader.varint()):  # groups of cards with the same set and variant
        cards = reader.varint()
        set_number, variant = reader.byte(), reader.byte()
        for _ in range(cards):
            code = card_code(reader, flagged, set_number, variant)
            into[code] = into.get(code, 0) + count


def read_section(reader: Reader, version: int, flagged: bool, max_count: int) -> dict[str, int]:
    cards: dict[str, int] = {}
    if version >= 5:  # only the copy counts that occur, each written out
        for _ in range(reader.varint()):
            count = reader.varint()
            read_groups(reader, count, flagged, cards)
    else:  # every count from the maximum down to 1
        for count in range(max_count, 0, -1):
            read_groups(reader, count, flagged, cards)
    return cards


def decode(code: str) -> CodedDeck:
    """The cards in a deck code. A damaged or unknown code is a PipelineError, never a guess."""
    text = "".join(code.split())  # line breaks or spaces from copying
    reader = Reader(base32_decode(text))
    header = reader.byte()
    if header >> 4 != FORMAT or not 1 <= header & 0x0F <= NEWEST_VERSION:
        raise PipelineError(f"That isn't a deck code this app can read (format {header >> 4}, version {header & 0x0F}).",
                            BAD_CODE_FIX)
    version = header & 0x0F
    if version >= 5:
        prefix = reader.byte()
        if prefix > 1:
            raise PipelineError("The deck code is damaged (a bad prefix byte).", BAD_CODE_FIX)
        flagged = prefix == 1
    else:
        flagged = version >= 4
    main = read_section(reader, version, flagged, MAX_MAIN_COUNT)
    sideboard = read_section(reader, version, flagged, MAX_SIDE_COUNT) if version >= 2 else {}
    champion = None
    if version >= 3 and reader.byte() == 1:
        champion = card_code(reader, flagged, reader.byte(), reader.byte())
    if version >= 6 and reader.varint() > 0:
        raise PipelineError("This deck brings extra Legends (like a Neeko deck), which our deck builder can't hold yet.",
                            "Build it here with its starting Legend, and keep the extra Legends in the description.")
    if not main and not sideboard:
        raise PipelineError("The deck code has no cards in it.", BAD_CODE_FIX)
    return CodedDeck(main, sideboard, champion, version)


def looks_like_code(text: str) -> bool:
    """Is this pasted text a deck code? Codes are long, upper case, of the code letters only,
    and start with a format-1 byte (so with "C"); a card name never looks like that."""
    if " " in text.strip() or "\t" in text:
        return False  # a code has no spaces (a long one may be wrapped onto several lines)
    word = "".join(text.split())
    if len(word) < MIN_CODE_LENGTH or any(ch not in ALPHABET for ch in word):
        return False
    first = ALPHABET.index(word[0]) << 3 | ALPHABET.index(word[1]) >> 2
    return first >> 4 == FORMAT and 1 <= first & 0x0F <= NEWEST_VERSION


# --- Card codes <-> our cards ---------------------------------------------------------------------


def catalog_ids(code: str, matcher: CardMatcher) -> list[str]:
    """Our card ids for a code card: "OGN-299s" is our "ogn-299*" (the signed printing)."""
    set_code, _, number = code.partition("-")
    if number.endswith("s"):
        number = number[:-1] + "*"
    return matcher.cards_for_set_number(set_code, number)


def deck_from_code(code: str, matcher: CardMatcher, catalog: DeckCatalog) -> dict[str, dict[str, int]]:
    """{section: {card id: copies}} from a deck code. Every card must be in our catalog; the
    ones that aren't are all named (PipelineError)."""
    coded = decode(code)
    found: dict[str, str] = {}
    unknown = []
    for card in [*coded.main, *coded.sideboard, *([coded.champion] if coded.champion else [])]:
        ids = [i for i in catalog_ids(card, matcher) if i in catalog.cards]
        if ids:
            found[card] = ids[0]  # several = normal and promo printings of one code: the first is the best guess
        else:
            unknown.append(card)
    if unknown:
        raise PipelineError(f"The deck code has card(s) our card list doesn't: {', '.join(sorted(set(unknown)))}.",
                            "If they're from a new set, run `update`; otherwise paste the decklist as text instead.")
    deck: dict[str, dict[str, int]] = {}

    def add(section: str, card_id: str, copies: int) -> None:
        rows = deck.setdefault(section, {})
        rows[card_id] = rows.get(card_id, 0) + copies

    main = dict(coded.main)
    if coded.champion is not None:
        add("champion", found[coded.champion], 1)
        if main.get(coded.champion):  # the champion is also counted in the main deck
            main[coded.champion] -= 1
    for card, copies in main.items():
        if copies:
            add(default_section(catalog.cards[found[card]]), found[card], copies)
    for card, copies in coded.sideboard.items():
        add("sideboard", found[card], copies)
    return deck


# --- Encoding (our "Copy deck code") ------------------------------------------------------------

CODABLE_NUMBER = re.compile(r"^(\d+|r\d+|sp\d+)([ab*]?)$")  # "084a", "r01", "sp1", "299*"


def code_for(riftbound_id: str) -> str | None:
    """Our card's code ("ven-084a-166" -> "VEN-084a"), or None when no code can hold it
    (a set the format doesn't list, like the OPP promos)."""
    parts = riftbound_id.split("-")
    if len(parts) < 2 or parts[0].upper() not in SET_NUMBERS:
        return None
    number = CODABLE_NUMBER.match(parts[1].lower())
    if number is None:
        return None
    return f"{parts[0].upper()}-{number.group(1).upper()}{number.group(2)}"


def deck_code(deck: DeckList, catalog: DeckCatalog) -> str:
    """A deck code for one of our decks. A printing no code can hold (a promo) is written as
    another printing of the same name; a name with none is refused (PipelineError)."""
    by_name: dict[str, list[str]] = {}
    for card_id, card in sorted(catalog.cards.items()):
        by_name.setdefault(card.name, []).append(card_id)

    def code(card_id: str) -> str:
        card = catalog.cards.get(card_id)
        others = by_name.get(card.name, []) if card else []
        for candidate in [card_id, *others]:
            if (found := code_for(catalog.riftbound_ids.get(candidate, ""))) is not None:
                return found
        raise PipelineError(f"{card.name if card else card_id} can't be written in a deck code (no printing from a set the format knows).",
                            "Share the deck as text instead (Copy list).")

    main: dict[str, int] = {}
    sideboard: dict[str, int] = {}
    for section, rows in deck.items():
        into = sideboard if section == "sideboard" else main  # the code keeps only the sideboard apart
        for card_id, copies in rows.items():
            into[code(card_id)] = into.get(code(card_id), 0) + copies
    champion = next(iter(deck.get("champion", {})), None)
    return encode(main, sideboard, code(champion) if champion else None)


def split_code(card: str) -> tuple[int, int, int, int]:
    """("VEN-SP1a") -> (set number, variant number, flag, number)."""
    set_code, _, rest = card.partition("-")
    digits = rest.rstrip("abcdefghijklmnopqrstuvwxyz*")
    variant = VARIANTS[rest[len(digits):]]
    if digits.startswith("SP"):
        return SET_NUMBERS[set_code], variant, SPECIAL, int(digits[2:])
    if digits.startswith("R"):
        return SET_NUMBERS[set_code], variant, RUNE, int(digits[1:])
    return SET_NUMBERS[set_code], variant, NORMAL, int(digits)


def write_groups(cards: list[str], flagged: bool) -> bytes:
    groups: dict[tuple[int, int], list[tuple[int, int]]] = {}
    for card in cards:
        set_number, variant, flag, number = split_code(card)
        groups.setdefault((set_number, variant), []).append((flag, number))
    out = bytearray(varint(len(groups)))
    for (set_number, variant), numbers in sorted(groups.items()):
        out += varint(len(numbers)) + bytes([set_number, variant])
        for flag, number in sorted(numbers):  # plain numbers, then R, then SP, like the library
            out += (bytes([flag]) if flagged else b"") + varint(number)
    return bytes(out)


def encode(main: dict[str, int], sideboard: dict[str, int], champion: str | None) -> str:
    """A deck code for card codes with copies; `main` includes the Chosen Champion's copy."""
    every = [*main, *sideboard, *([champion] if champion else [])]
    special = any(split_code(c)[2] == SPECIAL for c in every)
    rune = any(split_code(c)[2] == RUNE for c in every)
    big = max(main.values(), default=0) > MAX_MAIN_COUNT or max(sideboard.values(), default=0) > MAX_SIDE_COUNT
    version = 5 if special or big else 4 if rune else 3
    flagged = special or rune
    out = bytearray([FORMAT << 4 | version])
    if version >= 5:
        out.append(1 if flagged else 0)
    for section, max_count in ((main, MAX_MAIN_COUNT), (sideboard, MAX_SIDE_COUNT)):
        if version >= 5:
            counts = sorted(set(section.values()), reverse=True)
            out += varint(len(counts))
            for count in counts:
                out += varint(count) + write_groups([c for c, n in section.items() if n == count], flagged)
        else:
            for count in range(max_count, 0, -1):
                out += write_groups([c for c, n in section.items() if n == count], flagged)
    if champion is None:
        out.append(0)
    else:
        set_number, variant, flag, number = split_code(champion)
        out += bytes([1, set_number, variant]) + (bytes([flag]) if flagged else b"") + varint(number)
    return base32_encode(bytes(out))
