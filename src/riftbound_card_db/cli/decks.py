"""`deck`: saved decks from the command line (the web app's Decks tab is the main way in).

    deck list --user U              your decks, legal or not, and what finishing each costs you
    deck show ID --user U           one deck: cards, owned / missing, problems
    deck import FILE --user U       save a decklist file as a new deck (--name)
    deck export ID --user U         print a deck as a decklist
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
from riftbound_card_db.decks.text import export_text, import_text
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
            raise PipelineError("Say which file to import.", "Run `deck import LIST.txt --user U`.")
        path = Path(args.target)
        if not path.is_file():
            raise PipelineError(f"{path} does not exist.", "Check the file name.")
        cards = import_text(path.read_text(encoding="utf-8"), CardMatcher(paths.catalog_db), catalog)
        deck_id = decks.create_deck(con, user, args.name or path.stem, catalog, cards)
        print(f"Saved deck {deck_id} ({args.name or path.stem}). See it with `deck show {deck_id} --user {args.user}`.")
        return

    # show and export need a deck id
    if args.target is None or not args.target.isdigit():
        raise PipelineError("Say which deck, by its number.", "Find the numbers with `deck list --user U`.")
    deck = decks.get_deck(con, user, int(args.target))
    if args.action == "export":
        print(export_text(deck.cards, catalog), end="")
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
            row = s.rows[card.name]
            note = "owned" if row.missing == 0 else f"need {row.missing} more, {money(row.missing_cost)}"
            print(f"  {copies} {card.name}  [own {row.owned}/{row.needed}: {note}]")
    print(f"\nYou own {s.have} of {s.needed} cards; missing {s.missing}, {money(s.missing_cost)} to finish"
          + (f" (+{s.unpriced_missing} without a price)." if s.unpriced_missing else "."))
    if problems:
        print(f"\nNot legal yet ({len(problems)}):")
        for p in problems:
            print(f"  - {p.message}")
    else:
        print("\nLegal for constructed play.")
