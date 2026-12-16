"""Is a deck legal? The constructed (1v1 Standard) deck rules, as plain checks.

Every number and rule here comes from the official rules (docs/deck-builder-plan.md, section 1,
quotes the rule numbers): Core Rules 103 and Tournament Rules 402 / 601. Nothing here reads a
file, so each rule is tested on small made-up decks.

Two ideas the checks rely on:

- **Names, not printings.** The rules count copies by card name, and a ban covers every
  printing, so cards are compared by `DeckCard.name` (the decklist name from
  `key_cards.deck_names`: no "(Metal)" tag, one spelling for "Rengar, X" and "Rengar - X").
- **Domain Identity.** The Legend's domains decide which cards may be in the deck. A card fits
  when all its domains are among them; colourless cards (every battlefield) fit any deck.

**Neeko** ("Neeko, Blending In", RAD-167): "If Neeko is in your deck, choose 3 different legends
in addition to your starting legend. (Different means none match names.)" A deck with Neeko in
its main deck or sideboard keeps those 3 in the `extra_legend` section; community rulings
(2026-12-01) add that none may share a name with the starting Legend. They are outside the
main deck, so they don't count towards 40, copies or Domain Identity.
"""

from collections.abc import Mapping
from dataclasses import dataclass

from riftbound_card_db.catalog.match import normalise

# The parts of a deck, in the order pages and exports show them.
SECTIONS = ("legend", "extra_legend", "champion", "main", "battlefield", "rune", "sideboard")
SECTION_LABELS = {
    "legend": "Legend",
    "extra_legend": "Extra Legends (Neeko)",
    "champion": "Chosen Champion",
    "main": "Main deck",
    "battlefield": "Battlefields",
    "rune": "Runes",
    "sideboard": "Sideboard",
}
# Which card types each section takes. The Chosen Champion must also be a Champion unit with
# the Legend's tag; that is checked separately (it depends on the Legend).
DECK_CARD_TYPES = frozenset({"Unit", "Spell", "Gear"})
SECTION_TYPES = {
    "legend": frozenset({"Legend"}),
    "extra_legend": frozenset({"Legend"}),
    "champion": frozenset({"Unit"}),
    "main": DECK_CARD_TYPES,
    "battlefield": frozenset({"Battlefield"}),
    "rune": frozenset({"Rune"}),
    "sideboard": DECK_CARD_TYPES,
}

MAIN_DECK_SIZE = 40  # exactly, Chosen Champion included (Tournament Rules 402.1, 601.1.b)
MAX_COPIES = 3  # of one card name, over champion + main deck + sideboard (CR 103.2.b, TR 601.1.c.3)
MAX_SIGNATURE = 3  # Signature cards in total, any names (CR 103.2.d.1)
RUNE_COUNT = 12  # exactly (CR 103.3.a)
BATTLEFIELD_COUNT = 3  # exactly, each a different name (TR 402.1, CR 103.4.c)
MAX_SIDEBOARD = 10  # or fewer (TR 601.1.c.1)
COLORLESS = "Colorless"  # the catalog's domain for cards that fit any deck
NEEKO = "Neeko, Blending In"  # the card that brings extra Legends (RAD-167)
EXTRA_LEGEND_COUNT = 3  # "choose 3 different legends in addition to your starting legend"
# The deck's own cards, where Neeko can be and where Domain Identity applies.
PLAYED_SECTIONS = ("champion", "main", "battlefield", "rune", "sideboard")

# Copies of one name are counted over these together (MAX_COPIES).
LIMITED_SECTIONS = ("champion", "main", "sideboard")

# DeckList: {section: {card_id: copies}}, e.g. {"main": {"c7": 3}, "rune": {"c90": 6}}.
DeckList = Mapping[str, Mapping[str, int]]


@dataclass(frozen=True)
class DeckCard:
    """What the rules (and the deck pages) need to know about one card."""

    id: str
    name: str  # the decklist name (key_cards.deck_names): copies and bans go by this
    type: str  # Unit, Spell, Gear, Legend, Rune, Battlefield
    supertype: str | None  # Champion, Signature, Basic or None
    domains: tuple[str, ...]
    tags: tuple[str, ...]
    energy: int | None = None
    power: int | None = None


@dataclass(frozen=True)
class Problem:
    """One reason a deck isn't legal, written so it also says what to do."""

    section: str  # one of SECTIONS, or "" for the whole deck
    message: str
    counted: bool = False  # only the wrong number of cards: the pages show it as a counter ("0/3") instead


def champion_part(name: str) -> str:
    """The champion a card name is about, letters only: "Jinx - Rebel" and "Jinx, Rebel" -> "jinx"."""
    return normalise(name.split(" - ")[0].split(", ")[0])


def champion_tags(legend: DeckCard, champion_names: frozenset[str]) -> frozenset[str]:
    """The Legend's champion tag(s), letters only.

    A Legend's tags can include more than its champion ("Kennen" and "Yordle"); only a tag that
    names a champion counts (CR 103.2.a.2 matches "the tag on your Champion Legend" to the
    champion unit's tag). `champion_names` holds champion_part() of every Champion unit."""
    return frozenset(normalise(tag) for tag in legend.tags if normalise(tag) in champion_names)


def has_tag(card: DeckCard, tags: frozenset[str]) -> bool:
    return any(normalise(tag) in tags for tag in card.tags)


def fits_domains(card: DeckCard, identity: frozenset[str]) -> bool:
    """A card fits when every one of its domains is in the deck's Domain Identity (CR 103.1.b.4:
    a two-domain card needs both). Colourless cards fit every deck."""
    return all(domain == COLORLESS or domain in identity for domain in card.domains)


def count(deck: DeckList, *sections: str) -> int:
    return sum(sum(deck.get(section, {}).values()) for section in sections)


def copies_of(deck: DeckList, cards: Mapping[str, DeckCard], name: str, *sections: str) -> int:
    """Copies of a card name in these sections, over every printing."""
    return sum(copies for section in sections for card_id, copies in deck.get(section, {}).items()
               if card_id in cards and cards[card_id].name == name)


def plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def check_deck(
    deck: DeckList,
    cards: Mapping[str, DeckCard],
    champion_names: frozenset[str],
    banned: frozenset[str],
) -> list[Problem]:
    """Every reason the deck isn't legal for constructed play; [] means legal.

    - cards: a DeckCard for every card id in the deck (an id missing here was removed from
      the catalog by an update, and is reported).
    - champion_names: champion_part() of every Champion unit in the catalog.
    - banned: the banned names, normalised (banned.BanList.names).
    """
    problems: list[Problem] = []

    def problem(section: str, message: str, counted: bool = False) -> None:
        problems.append(Problem(section, message, counted))

    # Cards the catalog no longer has can't be checked further; everything else uses `known`.
    known: dict[str, dict[str, int]] = {section: {} for section in SECTIONS}
    for section in SECTIONS:
        for card_id, copies in deck.get(section, {}).items():
            if card_id in cards:
                known[section][card_id] = copies
            else:
                problem(section, f"A card ({card_id}) is no longer in the card catalog; remove it.")

    # Each card in a section that takes its type (a rune in the main deck can't be counted right).
    for section in SECTIONS:
        for card_id in known[section]:
            card = cards[card_id]
            if card.type not in SECTION_TYPES[section]:
                problem(section, f"{card.name} is a {card.type} and can't be in the {SECTION_LABELS[section].lower()}.")

    # Legend: exactly one. Without it there is no Domain Identity or champion tag to check against.
    legend_ids = list(known["legend"])
    legend = cards[legend_ids[0]] if len(legend_ids) == 1 and count(known, "legend") == 1 else None
    if legend is None:
        problem("legend", "Choose exactly one Legend." if legend_ids else "Choose a Legend.", counted=True)
    identity = frozenset(legend.domains) - {COLORLESS} if legend else frozenset()
    tags = champion_tags(legend, champion_names) if legend else frozenset()

    # Chosen Champion: one Champion unit with the Legend's tag.
    if count(known, "champion") != 1:
        problem("champion", "Choose one Chosen Champion." if count(known, "champion") == 0
                else "Choose only one Chosen Champion; put the other copies in the main deck.", counted=True)
    for card_id in known["champion"]:
        champion = cards[card_id]
        if champion.type != "Unit" or champion.supertype != "Champion":
            problem("champion", f"{champion.name} is not a Champion unit, so it can't be the Chosen Champion.")
        elif legend and not has_tag(champion, tags):
            wanted = " or ".join(t for t in legend.tags if normalise(t) in tags) or "matching"
            problem("champion", f"{champion.name} doesn't share the Legend's champion tag; choose a {wanted} champion.")

    # Main deck size: exactly 40 with the Chosen Champion.
    main_size = count(known, "main", "champion")
    if main_size < MAIN_DECK_SIZE:
        problem("main", f"The main deck has {main_size} of {MAIN_DECK_SIZE} cards (with the Chosen Champion); "
                        f"add {MAIN_DECK_SIZE - main_size}.", counted=True)
    elif main_size > MAIN_DECK_SIZE:
        problem("main", f"The main deck has {main_size} cards (with the Chosen Champion); "
                        f"remove {main_size - MAIN_DECK_SIZE} to get to {MAIN_DECK_SIZE}.", counted=True)

    # At most 3 of a name over champion, main deck and sideboard.
    copies_by_name: dict[str, int] = {}
    for section in LIMITED_SECTIONS:
        for card_id, copies in known[section].items():
            name = cards[card_id].name
            copies_by_name[name] = copies_by_name.get(name, 0) + copies
    for name, copies in sorted(copies_by_name.items()):
        if copies > MAX_COPIES:
            problem("main", f"{copies} copies of {name}; at most {MAX_COPIES} are allowed "
                            "(main deck, Chosen Champion and sideboard together).")

    # Signature cards: at most 3 in total, all with the Legend's champion tag.
    signature = [(cards[i], n) for section in ("main", "sideboard") for i, n in known[section].items()
                 if cards[i].supertype == "Signature"]
    signature_total = sum(n for _, n in signature)
    if signature_total > MAX_SIGNATURE:
        problem("main", f"{signature_total} Signature cards; at most {MAX_SIGNATURE} are allowed in total.")
    if legend:
        for card in sorted({card.name: card for card, _ in signature if not has_tag(card, tags)}.values(),
                           key=lambda c: c.name):
            problem("main", f"{card.name} is another champion's Signature card; only your Legend's are allowed.")

    # Domain Identity, for every card except the Legends themselves.
    if legend:
        allowed = " and ".join(sorted(identity)) or "no"
        for section in PLAYED_SECTIONS:
            for name in sorted({cards[i].name for i in known[section] if not fits_domains(cards[i], identity)}):
                problem(section, f"{name} is outside your Legend's domains ({allowed}).")

    # Battlefields: exactly 3, all different.
    battlefields = count(known, "battlefield")
    if battlefields != BATTLEFIELD_COUNT:
        problem("battlefield", f"{plural(battlefields, 'battlefield')}; choose exactly {BATTLEFIELD_COUNT}.", counted=True)
    battlefield_names = [cards[i].name for i, n in known["battlefield"].items() for _ in range(n)]
    for name in sorted({name for name in battlefield_names if battlefield_names.count(name) > 1}):
        problem("battlefield", f"{name} is in more than once; each battlefield must have a different name.")

    # Runes: exactly 12.
    runes = count(known, "rune")
    if runes != RUNE_COUNT:
        problem("rune", f"{plural(runes, 'rune')}; the rune deck needs exactly {RUNE_COUNT}.", counted=True)

    # Sideboard: 10 or fewer.
    sideboard = count(known, "sideboard")
    if sideboard > MAX_SIDEBOARD:
        problem("sideboard", f"The sideboard has {sideboard} cards; at most {MAX_SIDEBOARD} are allowed.", counted=True)

    # Neeko's extra Legends: exactly 3 with Neeko in the deck, all different names (also from
    # the starting Legend); none without her.
    extras = [cards[i] for i, n in known["extra_legend"].items() for _ in range(n)]
    if has_neeko(known, cards):
        if len(extras) != EXTRA_LEGEND_COUNT:
            change = (f"choose {EXTRA_LEGEND_COUNT - len(extras)} more" if len(extras) < EXTRA_LEGEND_COUNT
                      else f"remove {len(extras) - EXTRA_LEGEND_COUNT}")
            problem("extra_legend", f"With {NEEKO} in the deck, choose {EXTRA_LEGEND_COUNT} extra Legends "
                                    f"({len(extras)} so far); {change}.", counted=True)
        names = [card.name for card in extras]
        for name in sorted({n for n in names if names.count(n) > 1}):
            problem("extra_legend", f"{name} is an extra Legend more than once; each must have a different name.")
        if legend and legend.name in names:
            problem("extra_legend", f"{legend.name} is already your starting Legend; choose a different extra Legend.")
    elif extras:
        problem("extra_legend", f"Only a deck with {NEEKO} can have extra Legends; remove them, or add Neeko.")

    # Banned names, in any section.
    for section in SECTIONS:
        for name in sorted({cards[i].name for i in known[section] if normalise(cards[i].name) in banned}):
            problem(section, f"{name} is banned; replace it.")

    return problems


def has_neeko(deck: DeckList, cards: Mapping[str, DeckCard]) -> bool:
    """Is Neeko, Blending In in the deck (main deck, sideboard or any played section)?"""
    wanted = normalise(NEEKO)
    return any(card_id in cards and normalise(cards[card_id].name) == wanted
               for section in PLAYED_SECTIONS for card_id in deck.get(section, {}))


def is_banned(card: DeckCard, banned: frozenset[str]) -> bool:
    return normalise(card.name) in banned


def default_section(card: DeckCard) -> str:
    """Where a card goes when nobody says: by its type (a Unit goes in the main deck)."""
    return {"Legend": "legend", "Battlefield": "battlefield", "Rune": "rune"}.get(card.type, "main")
