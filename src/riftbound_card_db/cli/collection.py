"""Collection commands: scan, identify, collection, key-cards, import, remove, user, share, demo-users and backup."""

import argparse
from pathlib import Path

from riftbound_card_db.catalog.lookup import CardInfo, card_details, search_by_name
from riftbound_card_db.catalog.match import CardMatcher
from riftbound_card_db.catalog.prices import card_prices, finish_for, price_info
from riftbound_card_db.cli.common import acting_users, make_detector, make_reader
from riftbound_card_db.collection import bulk, db, demo
from riftbound_card_db.collection.key_cards import KEY_CARD_PRICE, key_cards
from riftbound_card_db.collection.owned import load_owned
from riftbound_card_db.collection.scan import (
    draw_outlines,
    load_photo,
    review_automatically,
    review_interactively,
    save_reviewed_scan,
    scan_photo,
)
from riftbound_card_db.errors import PipelineError
from riftbound_card_db.files import copy_new_files
from riftbound_card_db.paths import DataPaths
from riftbound_card_db.vision.embed import Embedder
from riftbound_card_db.vision.index import load_index


def cmd_scan(args: argparse.Namespace, paths: DataPaths) -> None:
    catalog_db = paths.catalog_db
    con = db.connect(paths.collection_db)
    viewer, owner, owner_name = acting_users(con, args)
    db.require(db.can_edit(con, viewer, owner), "change this collection")  # check before the slow part
    index = load_index(catalog_db, paths.index)
    photo_path = Path(args.photo)
    photo, photo_bytes = load_photo(photo_path)

    print("Loading the recognition model and scanning...")
    reader = make_reader(args, catalog_db)
    cards = scan_photo(photo, index, Embedder(), catalog_db, make_detector(args.detector), reader)
    print(f"Found {len(cards)} card(s).")
    if args.auto:
        decisions = review_automatically(cards)
        unsure = sum(1 for card in cards if card.needs_confirmation)
        printings = sum(1 for card in cards if card.several_printings and not card.needs_confirmation)
        if unsure:
            print(f"Skipped {unsure} card(s) the app wasn't sure about.")
        if printings:
            print(f"Skipped {printings} card(s) that exist in several printings with the same picture "
                  "(e.g. normal and Metal). Scan without --auto to choose the printing.")
    else:
        def search(text: str) -> list[CardInfo]:
            return search_by_name(catalog_db, text)

        try:
            # input() asks the user, print() shows text: the terminal versions of ask/show.
            decisions = review_interactively(cards, input, print, search)
        except (EOFError, KeyboardInterrupt) as e:  # Ctrl+D / Ctrl+C while answering
            raise PipelineError("Scan cancelled; nothing was saved.", "Run the scan again when you're ready.") from e
    # Normal or foil: --foil for a photo of foils, else normal; but a card printed in only
    # one finish always gets that one (known from the prices). The camera can't see foil.
    prices = card_prices(paths.prices_db, catalog_db, [d for d in decisions if d is not None])
    finishes = [finish_for(prices, d, "foil" if args.foil else "normal") for d in decisions]
    save_reviewed_scan(
        con,
        viewer_id=viewer,
        owner_id=owner,
        photo_bytes=photo_bytes,
        photo_suffix=photo_path.suffix or ".jpg",
        scans_dir=paths.scans,
        cards=cards,
        decisions=decisions,
        catalog_db=catalog_db,
        finishes=finishes,
    )

    added_ids = [card_id for card_id in decisions if card_id is not None]
    details = card_details(catalog_db, added_ids)
    skipped = len(decisions) - len(added_ids)
    print(f"\nAdded {len(added_ids)} card(s) to the collection of {owner_name!r}; skipped {skipped}.")
    for card_id, finish in zip(decisions, finishes):
        if card_id is not None:
            print(f"  + {details[card_id].label()}{' (foil)' if finish == 'foil' else ''}")


def cmd_identify(args: argparse.Namespace, paths: DataPaths) -> None:
    """Try the recognition on a photo without adding anything to a collection."""
    catalog_db = paths.catalog_db
    index = load_index(catalog_db, paths.index)
    photo, _ = load_photo(Path(args.photo))

    print("Loading the recognition models and looking at the photo...")
    reader = make_reader(args, catalog_db)
    cards = scan_photo(photo, index, Embedder(), catalog_db, make_detector(args.detector), reader)
    print(f"Found {len(cards)} card(s):")
    for number, card in enumerate(cards, 1):
        status = "NOT SURE, please check" if card.needs_confirmation else "confident"
        print(f"\nCard {number} ({status}, {card.how}):")
        for guess_number, candidate in enumerate(card.candidates[:3], 1):
            if card.show_scores:
                print(f"   {guess_number}. {candidate.card.label()}   score {candidate.score:.2f}")
            else:
                print(f"   {guess_number}. {candidate.card.label()}")
        if card.several_printings:
            print("   (this picture is used by several printings; only you can tell which one)")

    output = Path(args.output) if args.output else paths.identify_result
    draw_outlines(photo, cards).save(output, quality=90)
    print(f"\nThe photo with numbered outlines is saved as {output}")
    print(f"Open it from WSL with:  explorer.exe \"$(wslpath -w {output})\"")


def catalog_order(info: CardInfo) -> tuple[str, int, str]:
    """Sort like a binder: by set, then collector number, then name."""
    return info.set_id, info.collector_number, info.name


def cmd_collection(args: argparse.Namespace, paths: DataPaths) -> None:
    con = db.connect(paths.collection_db)
    viewer, owner, owner_name = acting_users(con, args)
    owned = load_owned(con, viewer, owner, paths.catalog_db, paths.prices_db)
    cards = owned.quantities
    if not cards:
        print(f"The collection of {owner_name!r} is empty. Add cards with `scan photo.jpg --user {owner_name}`.")
        return
    known = sorted(owned.details.values(), key=catalog_order)
    print(f"Collection of {owner_name!r}: {sum(cards.values())} cards, {len(cards)} different\n")
    print(f"{'Qty':>3}  {'Set':<4} {'#':>4}  {'Rarity':<9} Name")
    for info in known:
        foil = owned.finishes[info.id].get("foil", 0)
        note = f"  ({foil} foil)" if foil else ""
        print(f"{cards[info.id]:>3}  {info.set_id:<4} {info.collector_number:>4}  {info.rarity:<9} {info.name}{note}")
    if owned.value is not None and owned.prices_from is not None:
        value = owned.value
        unpriced = f"; {value.unpriced_copies} card(s) have no price" if value.unpriced_copies else ""
        print(f"\nEstimated value: ${value.total:,.2f} (TCGplayer market prices of {owned.prices_from.updated:%d %b %Y}{unpriced})")
    if owned.missing:
        # A card can disappear from the catalog if the API removes it; keep it, but say so.
        print(f"\n{len(owned.missing)} card id(s) are no longer in the catalog: {', '.join(owned.missing)}")


def cmd_key_cards(args: argparse.Namespace, paths: DataPaths) -> None:
    con = db.connect(paths.collection_db)
    viewer, owner, owner_name = acting_users(con, args)
    threshold = KEY_CARD_PRICE if args.min_price is None else args.min_price
    if price_info(paths.prices_db) is None:
        raise PipelineError("There are no prices yet, so no card counts as expensive.", "Run `uv run riftbound-card-db prices`.")
    found = key_cards(con, viewer, owner, paths.catalog_db, paths.prices_db, threshold)
    if not found:
        print(f"{owner_name!r} owns no card whose cheapest printing costs ${threshold:,.2f} or more.")
        return
    print(f"Key cards of {owner_name!r} (cheapest printing ${threshold:,.2f} or more): {len(found)}\n")
    print(f"{'Cheapest':>9}  {'Qty':>3}  Name")
    for card in found:
        print(f"{card.cheapest:>9,.2f}  {card.copies:>3}  {card.name}")


def find_in_collection(owned: dict[str, int], details: dict[str, CardInfo], text: str) -> list[str]:
    """Card ids in the collection matching `text`: an exact card id, or else part of a card name."""
    if text in owned:
        return [text]
    wanted = text.lower()
    matches = []
    for card_id in owned:
        info = details.get(card_id)
        if info is not None and wanted in info.name.lower():
            matches.append(card_id)
    return matches


def cmd_import(args: argparse.Namespace, paths: DataPaths) -> None:
    """Bulk add from a .txt list or a .csv file (docs/bulk-add-plan.md): show what each
    line matched, then add after asking (or straight away with --auto, exact matches only)."""
    con = db.connect(paths.collection_db)
    viewer, owner, owner_name = acting_users(con, args)
    if not args.dry_run:
        db.require(db.can_edit(con, viewer, owner), "change this collection")  # before reading the list
    path = Path(args.file)
    try:
        data = path.read_bytes()
    except OSError as e:
        raise PipelineError(f"Can't read {path}: {e.strerror}.", "Check the file name and folder.") from None
    is_csv = path.suffix.lower() == ".csv"
    if is_csv:
        lines, ignored = bulk.read_csv(data)
    else:
        lines, ignored = bulk.read_text(data.decode("utf-8-sig", errors="replace")), []
    matches = bulk.match_lines(lines, CardMatcher(paths.catalog_db))
    details = card_details(paths.catalog_db, [m.card_ids[0] for m in matches if m.card_ids])

    for m in matches:
        if not m.card_ids:
            print(f"  {m.status:<10} line {m.line.number}: {m.line.text}")
            continue
        foil = " foil" if m.line.finish == "foil" else ""
        note = ""
        if m.best_guess is None:
            note = "  (did you mean? not added unless chosen)"
        elif len(m.card_ids) > 1:
            note = f"  (likeliest of {len(m.card_ids)} printings)"
        print(f"  {m.status:<10} {m.line.quantity}{foil} x {details[m.card_ids[0]].label()}{note}  <- {m.line.text}")
    counts = {status: sum(1 for m in matches if m.status == status) for status in (bulk.EXACT, bulk.CHECK, bulk.NOT_FOUND)}
    print(f"{len(matches)} lines: {counts[bulk.EXACT]} exact, {counts[bulk.CHECK]} to check, {counts[bulk.NOT_FOUND]} not found.")
    if ignored:
        print(f"Columns not used: {', '.join(ignored)}.")
    if args.dry_run:
        return

    if args.auto:
        chosen = [m for m in matches if m.status == bulk.EXACT]
    else:
        chosen = [m for m in matches if m.best_guess]
        total = sum(m.line.quantity for m in chosen)
        question = (f"Add {total} copies to the collection of {owner_name!r}? Lines to check use the likeliest "
                    "printing; close names and lines not found are skipped. [y/N] ")
        if not chosen or input(question).strip().lower() not in ("y", "yes"):
            print("Nothing added. (Change the list, or use the web app's preview to pick each card.)")
            return
    # The same finish rule as scanning and the web preview: a foil-only card is saved as foil.
    prices = card_prices(paths.prices_db, paths.catalog_db, [m.card_ids[0] for m in chosen])
    copies: dict[tuple[str, str], int] = {}
    for m in chosen:
        key = (m.card_ids[0], finish_for(prices, m.card_ids[0], m.line.finish))
        copies[key] = copies.get(key, 0) + m.line.quantity
    if not copies:
        print("Nothing added: no line matched exactly.")
        return
    db.save_import(con, viewer, owner, copies, "csv" if is_csv else "text", len(lines), paths.catalog_db)
    print(f"Added {sum(copies.values())} copies to the collection of {owner_name!r}.")


def cmd_remove(args: argparse.Namespace, paths: DataPaths) -> None:
    """Remove copies of a card, e.g. one that was added by mistake."""
    con = db.connect(paths.collection_db)
    viewer, owner, owner_name = acting_users(con, args)
    owned = db.collection(con, viewer, owner)
    details = card_details(paths.catalog_db, list(owned))
    matches = find_in_collection(owned, details, args.card)

    if not matches:
        raise PipelineError(
            f"No card matching {args.card!r} is in the collection of {owner_name!r}.",
            f"Check the spelling, or list the collection with `uv run riftbound-card-db collection --user {args.user} --owner {owner_name}`.",
        )
    if len(matches) > 1:
        choices = "\n".join(f"  {card_id}  {details[card_id].label()}" for card_id in matches)
        raise PipelineError(
            f"{len(matches)} cards match {args.card!r}:\n{choices}",
            "Run the command again with the card id from the list instead of the name.",
        )

    card_id = matches[0]
    finish = "foil" if args.foil else "normal"
    had = db.collection_finishes(con, viewer, owner)[card_id].get(finish, 0)
    left = db.remove_card(con, viewer, owner, card_id, args.count, finish)
    removed = had - left  # can be less than --count if there weren't that many copies
    foil = " foil" if args.foil else ""  # normal copies need no word: they're the default
    print(f"Removed {removed}{foil} x {details[card_id].label()}; {left}{foil} left in the collection of {owner_name!r}.")


def cmd_user(args: argparse.Namespace, paths: DataPaths) -> None:
    con = db.connect(paths.collection_db)
    if args.action == "add":
        if not args.name:
            raise PipelineError("`user add` needs a name.", "Example: `uv run riftbound-card-db user add alex`.")
        db.add_user(con, args.name)
        print(f"Added user {args.name!r}.")
    elif args.action == "email":
        if not (args.name and args.email):
            raise PipelineError("`user email` needs a user and an email.", "Example: `uv run riftbound-card-db user email me you@gmail.com`.")
        db.set_email(con, args.name, args.email)
        print(f"The Google account {args.email!r} will sign in to the web app as {args.name!r}.")
    elif args.action == "admin":
        if not args.name:
            raise PipelineError("`user admin` needs a user.", "Example: `uv run riftbound-card-db user admin me` (add --remove to take it away).")
        db.set_admin(con, args.name, not args.remove)
        print(f"{args.name!r} is no longer an admin." if args.remove else f"{args.name!r} is now an admin.")
    else:
        admins = set(db.admin_names(con))
        for name, email in db.users_with_emails(con):
            line = name if email is None else f"{name}  <{email}>"
            print(line + ("  (admin)" if name in admins else ""))


def cmd_share(args: argparse.Namespace, paths: DataPaths) -> None:
    con = db.connect(paths.collection_db)
    owner, viewer = db.user_id(con, args.user), db.user_id(con, args.viewer)
    if args.level == "none":
        db.unshare(con, owner, viewer)
        print(f"{args.viewer!r} can no longer see the collection of {args.user!r}.")
    else:
        db.share(con, owner, viewer, args.level)
        print(f"{args.viewer!r} can now {args.level} the collection of {args.user!r}.")


def cmd_demo_users(args: argparse.Namespace, paths: DataPaths) -> None:
    con = db.connect(paths.collection_db)
    if args.remove:
        names = demo.remove_demo_users(con)
        print(f"Removed {len(names)} demo user(s): {', '.join(names)}." if names else "There are no demo users.")
        return
    names = demo.add_demo_users(con, args.user, paths.catalog_db, paths.prices_db, args.seed)
    print(f"Added {len(names)} demo users for {args.user!r} to try sharing with:")
    for user in demo.DEMO_USERS:
        theirs = f"shares {user.shares_with_you} with you" if user.shares_with_you else "shares nothing with you (403)"
        yours = f", you share {user.you_share}" if user.you_share else ""
        print(f"  {user.name:<10} {user.unique_cards:>2} different cards, {theirs}{yours}")
    print(f"Try it: `uv run riftbound-card-db web --no-login --user {args.user}`, then Shared, or Settings → Switch user.")
    print(f"Remove them with `uv run riftbound-card-db demo-users --remove --user {args.user}`.")


def cmd_backup(args: argparse.Namespace, paths: DataPaths) -> None:
    target = db.backup(paths.collection_db, args.to or paths.backups)
    print(f"Backed up the collections to {target}.")
    if args.to is None:
        print("It's on the same disk as the database; copy it somewhere else too, or use --to.")
        return
    # Photos only go to another folder (--to): a second copy on the same disk adds nothing.
    # They are kept for training (saved scans, and every upload while KEEP_UPLOADS=true).
    for name, folder in (("scans", paths.scans), ("uploads", paths.uploads)):
        copied = copy_new_files(folder, args.to / name)
        print(f"Copied {copied} new file(s) from {folder} to {args.to / name}.")
