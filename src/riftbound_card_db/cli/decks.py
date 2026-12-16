"""`deck`: saved decks from the command line (the web app's Decks tab is the main way in).

    deck list --user U              your decks, legal or not, and what finishing each costs you
    deck show ID --user U           one deck: cards, owned / missing, problems
    deck import FILE --user U       save a decklist file as a new deck (--name)
    deck import CODE|LINK --user U  ... or a deck code, or a Piltover Archive deck link
    deck export ID --user U         print a deck as a decklist
    deck code ID --user U           print a deck's deck code (for other deck sites)
    deck bans --user U              the ban list, checked against the catalog
"""

import argparse
from pathlib import Path

from riftbound_card_db.catalog.match import CardMatcher
from riftbound_card_db.collection import db, decks
from riftbound_card_db.decks.banned import check_names, load_banned
from riftbound_card_db.decks.cards import load_deck_catalog
from riftbound_card_db.decks.rules import SECTION_LABELS, SECTIONS, check_deck
from riftbound_card_db.decks.summary import cheapest_prices, summarise
from riftbound_card_db.decks import links
from riftbound_card_db.decks.code import deck_code, looks_like_code
from riftbound_card_db.decks.importing import read_deck
from riftbound_card_db.decks.text import ImportProblem, export_text
from riftbound_card_db.errors import PipelineError
from riftbound_card_db.paths import DataPaths


def money(amount: float | None) -> str:
    return "no price" if amount is None else f"${amount:,.2f}"


def cmd_deck(args: argparse.Namespace, paths: DataPaths) -> None:
    con = db.connect(paths.collection_db)
    user = db.user_id(con, args.user)
    catalog = load_deck_catalog(paths.catalog_db)
    ban_list = load_banned()

    if args.action == "bans":
        check_names(ban_list, (card.name for card in catalog.cards.values()))
        print(f"Banned in {ban_list.format}, as of {ban_list.updated} ({ban_list.source}):")
        for ban in ban_list.bans:
            print(f"  {ban.since}  {ban.name}")
        print(f"All {len(ban_list.bans)} names match cards in the catalog.")
        return

    if args.action == "list":
        found = decks.my_decks(con, user)
        if not found:
            print(f"{args.user!r} has no decks yet. Build one in the web app (Decks), or `deck import FILE`.")
            return
        owned = db.collection(con, user, user)
        names = {catalog.cards[i].name for d in found for i in d.card_ids() if i in catalog.cards}
        cheapest = cheapest_prices(paths.catalog_db, paths.prices_db, catalog, names)
        print(f"{'Id':>4}  {'Legal':5}  {'Owned':>7}  Name: what the missing cards cost you")
        for deck in found:
            legal = not check_deck(deck.cards, catalog.cards, catalog.champion_names, ban_list.names)
            s = summarise(deck.cards, catalog, owned, cheapest)
            cost = "all owned" if s.missing == 0 else money(s.missing_cost) + (
                f" + {s.unpriced_missing} unpriced" if s.unpriced_missing else "")
            print(f"{deck.id:>4}  {'yes' if legal else 'no':5}  {s.have:>3}/{s.needed:<3}  "
                  f"{deck.name}{' (public)' if deck.public else ''}: {cost}")
        return

    if args.action == "import":
        if args.target is None:
            raise PipelineError("Say what to import.", "Run `deck import LIST.txt --user U` (or a deck code, or a deck link).")
        path = Path(args.target)
        if not path.is_file() and not looks_like_code(args.target) and not links.looks_like_link(args.target):
            raise PipelineError(f"{path} does not exist, and it isn't a deck code or link.", "Check the file name.")
        text = path.read_text(encoding="utf-8") if path.is_file() else args.target
        imported = read_deck(text, CardMatcher(paths.catalog_db), catalog, fetch=links.download)
        legend = next(iter(imported.cards.get("legend", {})), None)
        name = args.name or (path.stem if path.is_file() else
                             f"{catalog.cards[legend].name} deck"[:decks.NAME_LIMIT] if legend else "Imported deck")
        deck_id = decks.create_deck(con, user, name, catalog, imported.cards)
        decks.set_problems(con, user, deck_id, imported.problems)
        print(f"Saved deck {deck_id} ({name}) from a {imported.source}. See it with `deck show {deck_id} --user {args.user}`.")
        print_problems(imported.problems)
        return

    # show, export and code need a deck id
    if args.target is None or not args.target.isdigit():
        raise PipelineError("Say which deck, by its number.", "Find the numbers with `deck list --user U`.")
    deck = decks.get_deck(con, user, int(args.target))
    if args.action == "export":
        print(export_text(deck.cards, catalog), end="")
        return
    if args.action == "code":
        print(deck_code(deck.cards, catalog))
        return

    owned = db.collection(con, user, user)
    names = {catalog.cards[i].name for i in deck.card_ids() if i in catalog.cards}
    s = summarise(deck.cards, catalog, owned, cheapest_prices(paths.catalog_db, paths.prices_db, catalog, names))
    problems = check_deck(deck.cards, catalog.cards, catalog.champion_names, ban_list.names)
    print(f"{deck.name} (deck {deck.id}, by {deck.owner_name}){' · public' if deck.public else ''}")
    for section in SECTIONS:
        rows = deck.cards.get(section, {})
        if not rows:
            continue
        print(f"\n{SECTION_LABELS[section]}:")
        for card_id, copies in sorted(rows.items(), key=lambda r: catalog.cards[r[0]].name if r[0] in catalog.cards else r[0]):
            card = catalog.cards.get(card_id)
            if card is None:
                print(f"  {copies} {card_id} (no longer in the catalog)")
                continue
            row = s.rows.get(card.name)
            if row is None:  # a rune: not counted as owned or missing
                print(f"  {copies} {card.name}")
                continue
            note = "owned" if row.missing == 0 else f"need {row.missing} more, {money(row.missing_cost)}"
            print(f"  {copies} {card.name}  [own {row.owned}/{row.needed}: {note}]")
    print(f"\nYou own {s.have} of {s.needed} cards; missing {s.missing}, {money(s.missing_cost)} to finish"
          + (f" (+{s.unpriced_missing} without a price)." if s.unpriced_missing else "."))
    print_problems(decks.deck_problems(con, user, deck.id) if deck.owner_id == user else [])
    if problems:
        print(f"\nNot legal yet ({len(problems)}):")
        for p in problems:
            print(f"  - {p.message}")
    else:
        print("\nLegal for constructed play.")


def print_problems(problems: list[ImportProblem]) -> None:
    """The import lines that couldn't be read (kept with the deck until fixed in the builder)."""
    if not problems:
        return
    print(f"\n{len(problems)} line(s) of the import couldn't be read; fix them in the web app's deck builder:")
    for p in problems:
        print(f"  - {p.line + ': ' if p.line else ''}{p.message}")
