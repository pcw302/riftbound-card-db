"""Command-line entry point: `uv run riftbound-card-db <command>`."""

import argparse
import shutil
import sys
import time
from collections.abc import Callable
from pathlib import Path

from riftbound_card_db.catalog.build import build_db
from riftbound_card_db.catalog.checks import Catalog, validate_raw
from riftbound_card_db.catalog.fetch import fetch_catalog
from riftbound_card_db.catalog.images import download_images
from riftbound_card_db.catalog.lookup import CardInfo, card_details, search_by_name
from riftbound_card_db.catalog.prices import card_prices, collection_value, default_finish, price_info
from riftbound_card_db.collection import db
from riftbound_card_db.collection.scan import (
    draw_outlines,
    load_photo,
    review_automatically,
    review_interactively,
    save_reviewed_scan,
    scan_photo,
)
from riftbound_card_db.errors import PipelineError
from riftbound_card_db.paths import DATA_DIR
from riftbound_card_db.vision.detect import CardDetector, ClassicDetector
from riftbound_card_db.vision.embed import Embedder
from riftbound_card_db.vision.index import build_index, load_index
from riftbound_card_db.vision.read_text import CardReader, CardTextReader

# The AI detector, the benchmark and detector training need PyTorch and Ultralytics,
# which take several seconds to import. They are imported inside the commands that
# use them (make_detector, cmd_evaluate, cmd_train_detector), so simple commands
# like `collection` or `user list` start instantly.


def latest_raw_dir(data_dir: Path) -> Path:
    raw_root = data_dir / "raw"
    if raw_root.is_dir():
        folders = sorted(path for path in raw_root.glob("*") if path.is_dir())
    else:
        folders = []
    if not folders:
        raise PipelineError(
            f"No downloaded data found in {raw_root}.",
            "Run `uv run riftbound-card-db fetch` (or `update --source snapshot` to work offline).",
        )
    return folders[-1]  # folder names are UTC timestamps, so the last one is the newest


def resolve_raw_dir(args: argparse.Namespace) -> Path:
    if args.raw:
        return Path(args.raw)
    return latest_raw_dir(args.data_dir)


def cmd_fetch(args: argparse.Namespace) -> Path:
    print("Downloading cards and sets from the Riftcodex API...")
    raw_dir = fetch_catalog(args.data_dir / "raw")
    print(f"Saved to {raw_dir}")
    return raw_dir


def cmd_validate(args: argparse.Namespace, raw_dir: Path | None = None) -> Catalog:
    raw_dir = raw_dir or resolve_raw_dir(args)
    print(f"Validating {raw_dir}...")
    catalog = validate_raw(raw_dir)
    for warning in catalog.warnings:
        print(warning)
    print(f"OK: {len(catalog.cards)} cards in {len(catalog.sets)} sets.")
    return catalog


def cmd_build(args: argparse.Namespace, raw_dir: Path | None = None) -> None:
    catalog = cmd_validate(args, raw_dir)
    db_path = args.data_dir / "catalog.db"
    build_db(catalog, db_path, allow_shrink=args.allow_shrink)
    print(f"Built {db_path}")


def cmd_index(args: argparse.Namespace) -> None:
    catalog_db = args.data_dir / "catalog.db"
    print("Downloading card images (only ones not already saved)...")
    downloaded = download_images(catalog_db, args.data_dir / "images")
    print(f"Downloaded {downloaded} new image(s).")
    print("Updating the search index (the first run loads the CLIP model and embeds every card)...")
    embedded = build_index(catalog_db, args.data_dir / "images", args.data_dir / "index")
    print(f"Embedded {embedded} new image(s). Index is up to date.")


def cmd_update(args: argparse.Namespace) -> None:
    start = time.perf_counter()
    if args.source == "snapshot":
        raw_dir = args.data_dir / "snapshot"
        print(f"Using the committed offline snapshot in {raw_dir}")
    else:
        raw_dir = cmd_fetch(args)
    cmd_build(args, raw_dir)
    if not args.catalog_only:
        cmd_index(args)
    if not args.no_prices and args.source == "api":  # the snapshot source is for offline runs
        cmd_prices(args)
    print(f"Done in {time.perf_counter() - start:.0f} s.")


def cmd_prices(args: argparse.Namespace) -> None:
    from riftbound_card_db.catalog.prices import build_prices, fetch_prices

    print("Downloading TCGplayer prices from tcgcsv.com...")
    raw_dir = fetch_prices(args.data_dir / "raw_prices")
    count = build_prices(raw_dir, args.data_dir / "prices.db", allow_shrink=args.allow_shrink)
    print(f"Saved {count} prices to {args.data_dir / 'prices.db'} (raw files in {raw_dir}).")


def cmd_evaluate(args: argparse.Namespace) -> None:
    from riftbound_card_db.vision.ai_detect import AIDetector  # slow imports, see the note at the top
    from riftbound_card_db.vision.evaluate import (
        format_report,
        format_scene_report,
        run_benchmark,
        run_scene_benchmark,
        save_results,
    )

    catalog_db = args.data_dir / "catalog.db"
    index = load_index(catalog_db, args.data_dir / "index")
    embedder = Embedder()
    print(f"Simulating {args.samples} single-card photos (seed {args.seed}) and identifying them...")
    single = run_benchmark(catalog_db, args.data_dir / "images", index, embedder, args.samples, args.seed)
    print(format_report(single))
    detectors: list[CardDetector] = [ClassicDetector(), AIDetector()]
    scenes = []
    for detector in detectors:
        print(f"\nSimulating {args.photos} photos of several cards (seed {args.seed}), {detector.name} detector...")
        result = run_scene_benchmark(args.data_dir / "images", index, embedder, detector, args.photos, args.seed)
        scenes.append(result)
    print(format_scene_report(scenes))
    saved_to = save_results(single, scenes, args.data_dir / "benchmarks")
    print(f"\nSaved to {saved_to}")


def cmd_evaluate_real(args: argparse.Namespace) -> None:
    from riftbound_card_db.vision.evaluate_real import format_real_report, run_real_benchmark  # imports scan_photo

    catalog_db = args.data_dir / "catalog.db"
    index = load_index(catalog_db, args.data_dir / "index")
    print("Identifying the cards in every labelled real photo...")
    results = run_real_benchmark(
        args.data_dir / "real_photos", index, Embedder(), catalog_db, make_detector(args.detector), make_reader(args, catalog_db)
    )
    print(format_real_report(results))


def make_reader(args: argparse.Namespace, catalog_db: Path) -> CardReader | None:
    """The card text reader (OCR), unless --no-text was given."""
    if args.no_text:
        return None
    return CardTextReader(catalog_db)


def make_detector(name: str) -> CardDetector:
    if name == "ai":
        from riftbound_card_db.vision.ai_detect import AIDetector  # slow import, see the note at the top

        return AIDetector()
    return ClassicDetector()


def cmd_scan(args: argparse.Namespace) -> None:
    catalog_db = args.data_dir / "catalog.db"
    con = db.connect(args.data_dir / "collection.db")
    owner_name = args.owner or args.user  # your own collection unless --owner is given
    viewer = db.user_id(con, args.user)
    owner = db.user_id(con, owner_name)
    db.require(db.can_edit(con, viewer, owner), "change this collection")  # check before the slow part
    index = load_index(catalog_db, args.data_dir / "index")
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
    # Normal or foil: --foil for a photo of foils; otherwise foil only for cards that
    # are only printed in foil (known from the prices). The camera can't see foil.
    prices = card_prices(args.data_dir / "prices.db", catalog_db, [d for d in decisions if d is not None])
    finishes = ["foil" if args.foil else default_finish(prices, d) if d else "normal" for d in decisions]
    save_reviewed_scan(
        con,
        viewer_id=viewer,
        owner_id=owner,
        photo_bytes=photo_bytes,
        photo_suffix=photo_path.suffix or ".jpg",
        scans_dir=args.data_dir / "scans",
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


def cmd_identify(args: argparse.Namespace) -> None:
    """Try the recognition on a photo without adding anything to a collection."""
    catalog_db = args.data_dir / "catalog.db"
    index = load_index(catalog_db, args.data_dir / "index")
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

    output = Path(args.output) if args.output else args.data_dir / "identify_result.jpg"
    draw_outlines(photo, cards).save(output, quality=90)
    print(f"\nThe photo with numbered outlines is saved as {output}")
    print(f"Open it from WSL with:  explorer.exe \"$(wslpath -w {output})\"")


def catalog_order(info: CardInfo) -> tuple[str, int, str]:
    """Sort like a binder: by set, then collector number, then name."""
    return info.set_id, info.collector_number, info.name


def cmd_collection(args: argparse.Namespace) -> None:
    con = db.connect(args.data_dir / "collection.db")
    owner_name = args.owner or args.user
    finishes = db.collection_finishes(con, db.user_id(con, args.user), db.user_id(con, owner_name))
    cards = {card_id: sum(by_finish.values()) for card_id, by_finish in finishes.items()}
    if not cards:
        print(f"The collection of {owner_name!r} is empty. Add cards with `scan photo.jpg`.")
        return
    details = card_details(args.data_dir / "catalog.db", list(cards))
    known = [details[card_id] for card_id in cards if card_id in details]
    known.sort(key=catalog_order)
    print(f"Collection of {owner_name!r}: {sum(cards.values())} cards, {len(cards)} different\n")
    print(f"{'Qty':>3}  {'Set':<4} {'#':>4}  {'Rarity':<9} Name")
    for info in known:
        foil = finishes[info.id].get("foil", 0)
        note = f"  ({foil} foil)" if foil else ""
        print(f"{cards[info.id]:>3}  {info.set_id:<4} {info.collector_number:>4}  {info.rarity:<9} {info.name}{note}")
    prices_from = price_info(args.data_dir / "prices.db")
    if prices_from is not None:
        value = collection_value(finishes, card_prices(args.data_dir / "prices.db", args.data_dir / "catalog.db", list(cards)))
        unpriced = f"; {value.unpriced_copies} card(s) have no price" if value.unpriced_copies else ""
        print(f"\nEstimated value: ${value.total:,.2f} (TCGplayer market prices of {prices_from.updated:%d %b %Y}{unpriced})")
    unknown = [card_id for card_id in cards if card_id not in details]
    if unknown:
        # A card can disappear from the catalog if the API removes it; keep it, but say so.
        print(f"\n{len(unknown)} card id(s) are no longer in the catalog: {', '.join(unknown)}")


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


def cmd_remove(args: argparse.Namespace) -> None:
    """Remove copies of a card, e.g. one that was added by mistake."""
    con = db.connect(args.data_dir / "collection.db")
    owner_name = args.owner or args.user
    viewer = db.user_id(con, args.user)
    owner = db.user_id(con, owner_name)
    owned = db.collection(con, viewer, owner)
    details = card_details(args.data_dir / "catalog.db", list(owned))
    matches = find_in_collection(owned, details, args.card)

    if not matches:
        raise PipelineError(
            f"No card matching {args.card!r} is in the collection of {owner_name!r}.",
            "Check the spelling, or list the collection with `uv run riftbound-card-db collection`.",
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


def cmd_user(args: argparse.Namespace) -> None:
    con = db.connect(args.data_dir / "collection.db")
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
    else:
        for name, email in db.users_with_emails(con):
            print(name if email is None else f"{name}  <{email}>")


def cmd_web(args: argparse.Namespace) -> None:
    # Imported here: the web app pulls in FastAPI, uvicorn and Authlib, which the
    # other commands don't need.
    import uvicorn

    from riftbound_card_db.web.app import create_app
    from riftbound_card_db.web.config import load_config, no_login_config

    if args.no_login:
        # Without sign-in, anyone who can reach the app is that user, so only this
        # computer may connect.
        if args.host not in ("127.0.0.1", "localhost"):
            raise PipelineError(
                f"--no-login lets anyone who can connect act as {args.user!r}, so it only listens on this computer.",
                "Drop --host, or set up Google sign-in (docs/google-login.md) to open the app to other devices.",
            )
        db.user_id(db.connect(args.data_dir / "collection.db"), args.user)  # fails now if the user doesn't exist
        config = no_login_config(args.user, args.data_dir)
        print(f"TEST MODE: no sign-in, everyone is {args.user!r}. Only for this computer.")
    else:
        config = load_config(data_dir=args.data_dir)
    from riftbound_card_db.web.scanning import ModelScanner

    print("Loading the recognition models (a few seconds)...")
    scanner = ModelScanner(args.data_dir)  # once, here, not on every scan
    print(f"Open {config.public_url} (Ctrl+C to stop).")
    uvicorn.run(create_app(config, scanner=scanner), host=args.host, port=args.port, log_level="warning")


def cmd_share(args: argparse.Namespace) -> None:
    con = db.connect(args.data_dir / "collection.db")
    owner, viewer = db.user_id(con, args.user), db.user_id(con, args.viewer)
    if args.level == "none":
        db.unshare(con, owner, viewer)
        print(f"{args.viewer!r} can no longer see the collection of {args.user!r}.")
    else:
        db.share(con, owner, viewer, args.level)
        print(f"{args.viewer!r} can now {args.level} the collection of {args.user!r}.")


def cmd_train_identifier(args: argparse.Namespace) -> None:
    from riftbound_card_db.vision.train_identifier import (  # slow import (PyTorch), see the note at the top
        HEAD_PATH,
        format_training_report,
        install_head,
        train_identifier,
    )

    catalog_db = args.data_dir / "catalog.db"
    index = load_index(catalog_db, args.data_dir / "index")
    run_dir = args.data_dir / "identifier_runs" / f"seed{args.seed}"
    new_head, report = train_identifier(
        index, args.data_dir / "images", Embedder(), run_dir, args.photos_per_card, args.epochs, args.seed
    )
    print(format_training_report(report))
    if args.install:
        print(f"Installed the new identification layer as {install_head(new_head)}")
    else:
        print(f"Trained layer saved to {new_head} (the layer in use was NOT changed).")
        print(f"To use it: cp {new_head} {HEAD_PATH}  (or train with --install)")


def cmd_train_detector(args: argparse.Namespace) -> None:
    from riftbound_card_db.vision.train_detector import (  # slow import, see the note at the top
        DETECTOR_PATH,
        install_detector,
        train,
        write_dataset,
    )

    dataset_dir = args.data_dir / "detector_dataset"
    shutil.rmtree(dataset_dir, ignore_errors=True)  # always start fresh: same seed, same photos
    print(f"Rendering {args.photos} training + {args.val_photos} validation photos (seed {args.seed})...")
    data_yaml = write_dataset(args.data_dir / "images", dataset_dir, args.photos, args.val_photos, args.seed)
    print(f"Training for {args.epochs} epochs on CPU (this takes a while)...")
    new_weights = train(data_yaml, args.data_dir / "detector_runs", args.epochs, args.seed)
    if args.install:
        print(f"Installed the new detector as {install_detector(new_weights)}")
    else:
        print(f"Trained detector saved to {new_weights} (the detector in use was NOT changed).")
        print(f"To use it: cp {new_weights} {DETECTOR_PATH}  (or train with --install)")


def positive_int(text: str) -> int:
    """argparse type for options like --samples: a whole number of at least 1."""
    try:
        number = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a whole number") from None
    if number < 1:
        raise argparse.ArgumentTypeError(f"must be 1 or more, not {number}")
    return number


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="riftbound-card-db", description="Riftbound card scanner and collection.")
    parser.add_argument(
        "--data-dir", type=Path, default=DATA_DIR, help="where data is stored (default: the project's data/ folder)"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # `p` is the parser of the sub-command being set up; each block below starts a new one.
    sub.add_parser("fetch", help="download the card catalog into data/raw/<timestamp>/")

    p = sub.add_parser("validate", help="check a downloaded catalog")
    p.add_argument("--raw", help="raw folder to use (default: newest in data/raw/)")

    p = sub.add_parser("build", help="validate and build data/catalog.db")
    p.add_argument("--raw", help="raw folder to use (default: newest in data/raw/)")
    p.add_argument("--allow-shrink", action="store_true", help="accept a catalog much smaller than the current one")

    sub.add_parser("index", help="download missing card images and update the search index")

    p = sub.add_parser("update", help="fetch, build the catalog, and update the search index in one step")
    p.add_argument(
        "--source", choices=["api", "snapshot"], default="api",
        help="'snapshot' uses the committed copy in data/snapshot/ instead of the API",
    )
    p.add_argument(
        "--catalog-only", action="store_true",
        help="skip image download and indexing (needed for a fully offline run)",
    )
    p.add_argument("--allow-shrink", action="store_true", help="accept a catalog much smaller than the current one")
    p.add_argument("--no-prices", action="store_true", help="don't download TCGplayer prices")

    p = sub.add_parser("prices", help="download today's TCGplayer market prices (from tcgcsv.com)")
    p.add_argument("--allow-shrink", action="store_true", help="accept a price list much shorter than the current one")

    p = sub.add_parser("evaluate", help="measure detection and identification accuracy on simulated photos")
    p.add_argument("--samples", type=positive_int, default=300, help="number of simulated photos (default: 300)")
    p.add_argument("--photos", type=positive_int, default=40, help="number of simulated multi-card photos (default: 40)")
    p.add_argument("--seed", type=int, default=0, help="random seed; the same seed gives the same photos")

    # --user is "who is using the program". Until there are logins it's chosen
    # on the command line; --owner picks someone else's collection to act on.
    p = sub.add_parser("evaluate-real", help="measure accuracy on labelled real photos in data/real_photos/")
    p.add_argument("--detector", choices=["ai", "classic"], default="ai", help="how cards are found (default: ai)")
    p.add_argument("--no-text", action="store_true", help="don't read the printed code/name; use the picture only")

    p = sub.add_parser("scan", help="find and identify the cards in a photo and add them to a collection")
    p.add_argument("photo", help="photo file (JPG, PNG or HEIC)")
    p.add_argument("--user", default=db.DEFAULT_USER, help=f"who is scanning (default: {db.DEFAULT_USER})")
    p.add_argument("--owner", help="add to this user's collection instead (needs 'edit' permission)")
    p.add_argument("--auto", action="store_true", help="don't ask: add confident matches, skip unsure ones")
    p.add_argument("--detector", choices=["ai", "classic"], default="ai", help="how cards are found (default: ai)")
    p.add_argument("--no-text", action="store_true", help="don't read the printed code/name; use the picture only")
    p.add_argument("--foil", action="store_true", help="every card in the photo is foil (default: foil only for foil-only cards)")

    p = sub.add_parser("identify", help="test the recognition on a photo (adds nothing to a collection)")
    p.add_argument("photo", help="photo file (JPG, PNG or HEIC)")
    p.add_argument("--detector", choices=["ai", "classic"], default="ai", help="how cards are found (default: ai)")
    p.add_argument("--no-text", action="store_true", help="don't read the printed code/name; use the picture only")
    p.add_argument("--output", help="where to save the outlined photo (default: data/identify_result.jpg)")

    p = sub.add_parser("collection", help="list the cards in a collection")
    p.add_argument("--user", default=db.DEFAULT_USER, help=f"who is looking (default: {db.DEFAULT_USER})")
    p.add_argument("--owner", help="show this user's collection instead (needs permission)")

    p = sub.add_parser("remove", help="remove copies of a card from a collection")
    p.add_argument("card", help="the card's name (or part of it), or its card id")
    p.add_argument("--count", type=positive_int, default=1, help="how many copies to remove (default: 1)")
    p.add_argument("--user", default=db.DEFAULT_USER, help=f"who is removing (default: {db.DEFAULT_USER})")
    p.add_argument("--foil", action="store_true", help="remove foil copies (default: normal copies)")
    p.add_argument("--owner", help="remove from this user's collection instead (needs 'edit' permission)")

    p = sub.add_parser("user", help="list users, add one, or set the Google email that signs in as one")
    p.add_argument("action", choices=["list", "add", "email"])
    p.add_argument("name", nargs="?", help="name of the user to add or change")
    p.add_argument("email", nargs="?", help="for `email`: the Google account's email address")

    p = sub.add_parser("web", help="start the web app (sign in with Google; see docs/google-login.md)")
    # 127.0.0.1 = only this computer can connect. Phones reach it through an HTTPS
    # tunnel (see docs/google-login.md), because Google only signs people in to
    # localhost or https:// addresses.
    p.add_argument("--host", default="127.0.0.1", help="address to listen on (default: 127.0.0.1)")
    p.add_argument("--port", type=positive_int, default=8000, help="port (default: 8000)")
    # TEMPORARY, until Google sign-in is set up: lets the app be tried without keys.
    p.add_argument("--no-login", action="store_true", help="test mode: skip sign-in, everyone is --user (this computer only)")
    p.add_argument("--user", default=db.DEFAULT_USER, help=f"with --no-login: who everyone is (default: {db.DEFAULT_USER})")

    p = sub.add_parser("train-detector", help="train the AI card detector on simulated photos (about 2 hours)")
    p.add_argument("--photos", type=positive_int, default=1200, help="training photos to render (default: 1200)")
    p.add_argument("--val-photos", type=positive_int, default=200, help="validation photos (default: 200)")
    p.add_argument("--epochs", type=positive_int, default=30, help="passes over the training photos (default: 30)")
    p.add_argument("--seed", type=int, default=0, help="random seed for photos and training")
    p.add_argument("--install", action="store_true", help="replace the detector in use with the newly trained one")

    p = sub.add_parser("train-identifier", help="train the identification layer on simulated photos (~15 min)")
    p.add_argument("--photos-per-card", type=positive_int, default=6, help="simulated photos per card (default: 6)")
    p.add_argument("--epochs", type=positive_int, default=30, help="passes over the photos (default: 30)")
    p.add_argument("--seed", type=int, default=0, help="random seed for photos and training")
    p.add_argument("--install", action="store_true", help="use the newly trained layer from now on")

    p = sub.add_parser("share", help="let another user see or edit your collection")
    p.add_argument("viewer", help="the user to share with")
    p.add_argument("--level", choices=["view", "edit", "none"], default="view", help="'none' removes access")
    p.add_argument("--user", default=db.DEFAULT_USER, help=f"whose collection (default: {db.DEFAULT_USER})")
    return parser


# The value type is `object` because some commands return something (fetch returns
# the new folder, for update to use); main() ignores it.
COMMANDS: dict[str, Callable[[argparse.Namespace], object]] = {
    "fetch": cmd_fetch,
    "validate": cmd_validate,
    "build": cmd_build,
    "index": cmd_index,
    "update": cmd_update,
    "prices": cmd_prices,
    "evaluate": cmd_evaluate,
    "evaluate-real": cmd_evaluate_real,
    "scan": cmd_scan,
    "identify": cmd_identify,
    "collection": cmd_collection,
    "remove": cmd_remove,
    "user": cmd_user,
    "share": cmd_share,
    "web": cmd_web,
    "train-detector": cmd_train_detector,
    "train-identifier": cmd_train_identifier,
}


def main(argv: list[str] | None = None) -> int:
    args = make_parser().parse_args(argv)
    try:
        COMMANDS[args.command](args)
    except PipelineError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:  # Ctrl+C: stop quietly instead of printing a traceback
        print("\nCancelled.", file=sys.stderr)
        return 130  # the usual exit code for "stopped with Ctrl+C"
    return 0


if __name__ == "__main__":
    sys.exit(main())
