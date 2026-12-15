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
    [n] then n extra Legends              version 6+: a Neeko deck's (our extra_legend section)

Numbers are unsigned LEB128 varints (7 bits a byte, low bits first); set and variant are
single bytes. A card number's flag byte (v4, and v5+ with the prefix bit) is 0 = plain
"007", 1 = rune "R01", 2 = special "SP1".

A code holds card *codes* ("OGN-007a"), not sections: the Legend, runes and battlefields
ride in the main deck, which is why `deck_from_code` sorts cards by type, and the Chosen
Champion is also counted there (checked on a real Piltover Archive deck: its main deck of
40 includes the champion's one copy).

**A damaged code is read as far as it goes** (2026-12-01, asked for by the user): a code cut
off when copying, or with a wrong letter, still gives every card before the damage, and a
card we don't know is skipped; each comes back as an ImportProblem for the owner to fix. Only
a code where no card at all can be read is refused.
"""

import re
from dataclasses import dataclass, field

from riftbound_card_db.catalog.match import CardMatcher
from riftbound_card_db.decks.cards import DeckCatalog
from riftbound_card_db.decks.rules import DeckList, default_section
from riftbound_card_db.decks.text import ImportProblem, ReadDeck
from riftbound_card_db.errors import PipelineError

FORMAT = 1
NEWEST_VERSION = 6  # the newest version we can read; we write 3-6, choosing like the library
ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
# The library's tables. A set it doesn't list (promos: OPP, PR, JDG) can't be in a code.
SET_NUMBERS = {"OGN": 0, "OGS": 1, "ARC": 2, "SFD": 3, "UNL": 4, "VEN": 5, "RAD": 6}
VARIANTS = {"": 0, "a": 1, "*": 2, "b": 3}  # "*" = signed, as our catalog writes it (the library: "s")
NORMAL, RUNE, SPECIAL = 0, 1, 2  # card-number flag bytes
MAX_MAIN_COUNT, MAX_SIDE_COUNT = 12, 3  # the v1-v4 count walk
MIN_CODE_LENGTH = 20  # the shortest real deck (a Legend and a few cards) is longer

BAD_CODE_FIX = "Copy the deck code again from the site (all of it), or paste the decklist as text instead."


class CodeDamaged(Exception):
    """Reading stopped part-way: the cards read so far are kept (decode)."""


@dataclass
class CodedDeck:
    """What a code holds: card codes like "OGN-007a" with their copies."""
    main: dict[str, int] = field(default_factory=dict)  # Legend, Chosen Champion, main deck, runes, battlefields
    sideboard: dict[str, int] = field(default_factory=dict)
    champion: str | None = None
    legends: list[str] = field(default_factory=list)  # a Neeko deck's extra Legends (version 6)
    version: int = 0
    damage: str | None = None  # why reading stopped early; None for a whole code

    def card_count(self) -> int:
        return sum(self.main.values()) + sum(self.sideboard.values()) + len(self.legends)


# --- Bytes -------------------------------------------------------------------------------------


def base32_decode(text: str) -> tuple[bytes, str | None]:
    """The bytes of a code, and what stopped it early: a letter that can't be in a code ends
    it there (the bytes before it are still right)."""
    out = bytearray()
    buffer = bits = 0
    for position, char in enumerate(text.upper(), start=1):
        value = ALPHABET.find(char)
        if value < 0:
            return bytes(out), f"Letter {position} of the code (“{char}”) can't be in a deck code, so it was read up to there."
        buffer = (buffer << 5 | value) & 0xFFFF  # only the last few bits are ever needed
        bits += 5
        if bits >= 8:
            bits -= 8
            out.append(buffer >> bits & 0xFF)
    return bytes(out), None  # leftover bits (< 8) are padding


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
    """Reads a code's bytes front to back; running out means the code was cut off."""

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.at = 0

    def byte(self) -> int:
        if self.at >= len(self.data):
            raise CodeDamaged("The deck code is cut off, so only its start could be read.")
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
                raise CodeDamaged("The deck code has a number that is far too big, so it was read up to there.")


# --- Decoding ----------------------------------------------------------------------------------


def card_code(reader: Reader, flagged: bool, set_number: int, variant: int) -> str:
    sets = {number: code for code, number in SET_NUMBERS.items()}
    variants = {number: suffix for suffix, number in VARIANTS.items()}
    if set_number not in sets:
        raise CodeDamaged(f"The deck code has a set this app doesn't know (number {set_number}), "
                          "so it was read up to there. It may be from a set the app doesn't have yet.")
    if variant not in variants:
        raise CodeDamaged(f"The deck code has a card version this app doesn't know (number {variant}), "
                          "so it was read up to there.")
    flag = reader.byte() if flagged else NORMAL
    number = reader.varint()
    if flag == RUNE:
        text = f"R{number:02d}"
    elif flag == SPECIAL:
        text = f"SP{number}"
    elif flag == NORMAL:
        text = f"{number:03d}"
    else:
        raise CodeDamaged(f"The deck code has an unknown card-number kind ({flag}), so it was read up to there.")
    return f"{sets[set_number]}-{text}{variants[variant]}"


def read_groups(reader: Reader, count: int, flagged: bool, into: dict[str, int]) -> None:
    for _ in range(reader.varint()):  # groups of cards with the same set and variant
        cards = reader.varint()
        set_number, variant = reader.byte(), reader.byte()
        for _ in range(cards):
            code = card_code(reader, flagged, set_number, variant)
            into[code] = into.get(code, 0) + count


def read_section(reader: Reader, version: int, flagged: bool, max_count: int, into: dict[str, int]) -> None:
    """Fills `into` as it reads, so a code that breaks part-way keeps what came before."""
    if version >= 5:  # only the copy counts that occur, each written out
        for _ in range(reader.varint()):
            count = reader.varint()
            read_groups(reader, count, flagged, into)
    else:  # every count from the maximum down to 1
        for count in range(max_count, 0, -1):
            read_groups(reader, count, flagged, into)


def decode(code: str) -> CodedDeck:
    """The cards in a deck code, as far as it can be read (`damage` says why it stopped). A
    code that isn't one, or where no card can be read, is a PipelineError."""
    text = "".join(code.split())  # line breaks or spaces from copying
    data, damage = base32_decode(text)
    reader = Reader(data)
    try:
        header = reader.byte()
    except CodeDamaged:
        raise PipelineError("That deck code is empty or too short to read.", BAD_CODE_FIX) from None
    if header >> 4 != FORMAT or not 1 <= header & 0x0F <= NEWEST_VERSION:
        raise PipelineError(f"That isn't a deck code this app can read (format {header >> 4}, version {header & 0x0F}).",
                            BAD_CODE_FIX)
    deck = CodedDeck(version=header & 0x0F)
    try:
        if deck.version >= 5:
            prefix = reader.byte()
            if prefix > 1:
                raise CodeDamaged("The deck code is damaged (a bad prefix byte).")
            flagged = prefix == 1
        else:
            flagged = deck.version >= 4
        read_section(reader, deck.version, flagged, MAX_MAIN_COUNT, deck.main)
        if deck.version >= 2:
            read_section(reader, deck.version, flagged, MAX_SIDE_COUNT, deck.sideboard)
        if deck.version >= 3 and reader.byte() == 1:
            deck.champion = card_code(reader, flagged, reader.byte(), reader.byte())
        if deck.version >= 6:
            for _ in range(reader.varint()):
                deck.legends.append(card_code(reader, flagged, reader.byte(), reader.byte()))
    except CodeDamaged as e:
        deck.damage = damage or str(e)  # a bad letter is the cause of what follows
    if deck.card_count() == 0:
        raise PipelineError(deck.damage or "The deck code has no cards in it.", BAD_CODE_FIX)
    return deck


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


def deck_from_code(code: str, matcher: CardMatcher, catalog: DeckCatalog) -> ReadDeck:
    """A deck from a deck code: every card we know, sorted into sections, and an ImportProblem
    for each card we don't know and for damage that stopped the reading. Refuses
    (PipelineError) a code where none of the cards are ours."""
    coded = decode(code)
    main = dict(coded.main)
    if coded.champion is not None and main.get(coded.champion):
        main[coded.champion] -= 1  # the champion is also counted in the main deck: one copy is the champion
    read = ReadDeck()
    # (card code, copies, section; None = by its type)
    wanted: list[tuple[str, int, str | None]] = [
        *[(card, n, None) for card, n in main.items() if n],
        *[(card, n, "sideboard") for card, n in coded.sideboard.items()],
        *([(coded.champion, 1, "champion")] if coded.champion else []),
        *[(card, 1, "extra_legend") for card in coded.legends],
    ]
    for card, copies, section in wanted:
        ids = [i for i in catalog_ids(card, matcher) if i in catalog.cards]
        if not ids:
            read.problems.append(ImportProblem(section, f"{copies} {card}",
                                               f"{card} isn't in our card list (it may be from a new set). "
                                               "Type the card's name instead."))
            continue
        card_id = ids[0]  # several = normal and promo printings of one code: the first is the best guess
        read.add(section or default_section(catalog.cards[card_id]), catalog.ordinary_printing(card_id), copies)
    if coded.damage:
        read.problems.append(ImportProblem(None, "", f"{coded.damage} Paste the whole code again to get the rest, "
                                                     "or type the missing cards here."))
    if not read.cards:
        described = "; ".join(p.line or p.message for p in read.problems[:10])
        raise PipelineError(f"None of the deck code's cards are in our card list: {described}.",
                            "They may be from a set the app doesn't have yet; otherwise paste the decklist as text instead.")
    return read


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
        raise PipelineError(f"{card.name if card else card_id} can't be written in a deck code "
                            "(no printing from a set the format knows).", "Share the deck as text instead (Copy list).")

    main: dict[str, int] = {}
    sideboard: dict[str, int] = {}
    legends: list[str] = []
    for section, rows in deck.items():
        for card_id, copies in rows.items():
            if section == "extra_legend":
                legends += [code(card_id)] * copies  # in their own block, never in the main list
                continue
            into = sideboard if section == "sideboard" else main  # the code keeps only the sideboard apart
            into[code(card_id)] = into.get(code(card_id), 0) + copies
    champion = next(iter(deck.get("champion", {})), None)
    return encode(main, sideboard, code(champion) if champion else None, legends)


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


def write_card(card: str, flagged: bool) -> bytes:
    """One card on its own (the Chosen Champion, an extra Legend): set, variant, number."""
    set_number, variant, flag, number = split_code(card)
    return bytes([set_number, variant]) + (bytes([flag]) if flagged else b"") + varint(number)


def encode(main: dict[str, int], sideboard: dict[str, int], champion: str | None, legends: list[str] | None = None) -> str:
    """A deck code for card codes with copies; `main` includes the Chosen Champion's copy.
    The version is the library's choice: 6 with extra Legends, 5 with an SP card or a count
    over 12 (sideboard 3), 4 with a rune number, else 3."""
    legends = legends or []
    every = [*main, *sideboard, *([champion] if champion else []), *legends]
    special = any(split_code(c)[2] == SPECIAL for c in every)
    rune = any(split_code(c)[2] == RUNE for c in every)
    big = max(main.values(), default=0) > MAX_MAIN_COUNT or max(sideboard.values(), default=0) > MAX_SIDE_COUNT
    version = 6 if legends else 5 if special or big else 4 if rune else 3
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
    if champion:
        out += bytes([1]) + write_card(champion, flagged)
    else:
        out.append(0)  # no Chosen Champion
    if version >= 6:
        out += varint(len(legends))
        for legend in legends:
            out += write_card(legend, flagged)
    return base32_encode(bytes(out))
