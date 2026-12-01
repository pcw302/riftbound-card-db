"""Command-line entry point: `uv run riftbound-card-db <command>`.

This file holds the argument parser and the table of commands; the commands live in
catalog.py, collection.py, vision.py and web.py next to it.

The AI detector, the benchmark and training need PyTorch and Ultralytics, which take
several seconds to import. They are imported inside the commands that use them
(make_detector, cmd_evaluate, cmd_train_detector), so simple commands like
`collection` or `user list` start instantly.
"""

import argparse
import sys
from collections.abc import Callable
from pathlib import Path

from riftbound_card_db.cli.catalog import (
    cmd_build,
    cmd_check_sets,
    cmd_fetch,
    cmd_index,
    cmd_prices,
    cmd_update,
    cmd_validate,
)
from riftbound_card_db.cli.collection import (
    cmd_backup,
    cmd_collection,
    cmd_demo_users,
    cmd_identify,
    cmd_import,
    cmd_key_cards,
    cmd_remove,
    cmd_scan,
    cmd_share,
    cmd_user,
)
from riftbound_card_db.cli.decks import cmd_deck
from riftbound_card_db.cli.vision import cmd_evaluate, cmd_evaluate_real, cmd_figures, cmd_train_detector, cmd_train_identifier
from riftbound_card_db.cli.web import cmd_web
from riftbound_card_db.collection import db
from riftbound_card_db.errors import PipelineError
from riftbound_card_db.paths import DATA_DIR, DataPaths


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
    p = sub.add_parser("fetch", help="download the card catalog into data/raw/<timestamp>/")
    p.add_argument("--keep-riftcodex", action="store_true",
                   help="don't ask Riftcodex (copy its files from the newest raw folder); download only RiftHunt's sets")

    p = sub.add_parser("validate", help="check a downloaded catalog")
    p.add_argument("--raw", help="raw folder to use (default: newest in data/raw/)")

    p = sub.add_parser("build", help="validate and build data/catalog.db")
    p.add_argument("--raw", help="raw folder to use (default: newest in data/raw/)")
    p.add_argument("--allow-shrink", action="store_true", help="accept a catalog much smaller than the current one")

    sub.add_parser("index", help="download missing card images and update the search index")

    p = sub.add_parser("update", help="fetch, build the catalog, and update the search index in one step")
    p.add_argument(
        "--source", choices=["api", "supplement", "snapshot"], default="api",
        help="'snapshot' uses the committed copy in data/snapshot/ instead of the API; 'supplement' "
             "keeps the newest Riftcodex download and only fetches RiftHunt's sets (for when Riftcodex is down)",
    )
    p.add_argument(
        "--catalog-only", action="store_true",
        help="skip image download and indexing (needed for a fully offline run)",
    )
    p.add_argument("--allow-shrink", action="store_true", help="accept a catalog much smaller than the current one")
    p.add_argument("--no-prices", action="store_true", help="don't download TCGplayer prices")

    p = sub.add_parser("prices", help="download today's TCGplayer market prices (from tcgcsv.com)")
    p.add_argument("--allow-shrink", action="store_true", help="accept a price list much shorter than the current one")

    sub.add_parser("check-sets", help="ask the API whether it lists sets the catalog doesn't have yet")

    p = sub.add_parser("evaluate", help="measure detection and identification accuracy on simulated photos")
    p.add_argument("--samples", type=positive_int, default=300, help="number of simulated photos (default: 300)")
    p.add_argument("--photos", type=positive_int, default=40, help="number of simulated multi-card photos (default: 40)")
    p.add_argument("--seed", type=int, default=0, help="random seed; the same seed gives the same photos")

    sub.add_parser("figures", help="redraw the admin page's figures from saved results (data/figures/)")

    # --user is "who is using the program" and must always be given: there is no
    # default user, so a command never acts on someone's collection by accident.
    # --owner picks someone else's collection to act on.
    p = sub.add_parser("evaluate-real", help="measure accuracy on labelled real photos in data/real_photos/")
    p.add_argument("--detector", choices=["ai", "classic"], default="ai", help="how cards are found (default: ai)")
    p.add_argument("--head", type=Path, help="identification layer to score (default: models/identify_head.npy)")
    p.add_argument("--detector-weights", type=Path, help="detector weights to score, with --detector ai (default: models/card_detector.pt)")
    p.add_argument("--out", type=Path, help="where to save the results (default: data/benchmarks/real/<UTC time>.json)")
    p.add_argument("--no-text", action="store_true", help="don't read the printed code/name; use the picture only")

    p = sub.add_parser("scan", help="find and identify the cards in a photo and add them to a collection")
    p.add_argument("photo", help="photo file (JPG, PNG or HEIC)")
    p.add_argument("--user", required=True, help="who is scanning (required)")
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
    p.add_argument("--user", required=True, help="who is looking (required)")
    p.add_argument("--owner", help="show this user's collection instead (needs permission)")

    p = sub.add_parser("key-cards", help="list the expensive cards (>= $10) in a collection, which top decks are built around")
    p.add_argument("--user", required=True, help="who is looking (required)")
    p.add_argument("--owner", help="show this user's key cards instead (needs permission)")
    p.add_argument("--min-price", type=float, default=None, help="price line in dollars (default: $10)")

    p = sub.add_parser("deck", help="saved decks: list, show, import or export one, or check the ban list")
    p.add_argument("action", choices=["list", "show", "import", "export", "code", "bans"])
    p.add_argument("target", nargs="?",
                   help="show/export/code: the deck's number; import: a decklist file, a deck code or a Piltover Archive link")
    p.add_argument("--user", required=True, help="whose decks (required)")
    p.add_argument("--name", help="import: the new deck's name (default: the file name, or the Legend's)")

    p = sub.add_parser("import", help="add a list of cards (.txt, one per line, or .csv) to a collection")
    p.add_argument("file", help="the list: lines like '3x Jinx - Loose Cannon' or 'OGN-202 foil', or a CSV export")
    p.add_argument("--user", required=True, help="who is adding (required)")
    p.add_argument("--owner", help="add to this user's collection instead (needs 'edit' permission)")
    p.add_argument("--auto", action="store_true", help="don't ask: add exact matches only, list the rest")
    p.add_argument("--dry-run", action="store_true", help="only show what each line matched")

    p = sub.add_parser("remove", help="remove copies of a card from a collection")
    p.add_argument("card", help="the card's name (or part of it), or its card id")
    p.add_argument("--count", type=positive_int, default=1, help="how many copies to remove (default: 1)")
    p.add_argument("--user", required=True, help="who is removing (required)")
    p.add_argument("--foil", action="store_true", help="remove foil copies (default: normal copies)")
    p.add_argument("--owner", help="remove from this user's collection instead (needs 'edit' permission)")

    p = sub.add_parser("user", help="list users, add one, set the Google email that signs in as one, or make one an admin")
    p.add_argument("action", choices=["list", "add", "email", "admin"])
    p.add_argument("name", nargs="?", help="name of the user to add or change")
    p.add_argument("email", nargs="?", help="for `email`: the Google account's email address")
    p.add_argument("--remove", action="store_true", help="with admin: take admin away")

    p = sub.add_parser("web", help="start the web app (sign in with Google; see docs/google-login.md)")
    # 127.0.0.1 = only this computer can connect. Phones reach it through an HTTPS
    # tunnel (see docs/google-login.md), because Google only signs people in to
    # localhost or https:// addresses.
    p.add_argument("--host", default="127.0.0.1", help="address to listen on (default: 127.0.0.1)")
    p.add_argument("--port", type=positive_int, default=8000, help="port (default: 8000)")
    # TEMPORARY, until Google sign-in is set up: lets the app be tried without keys.
    p.add_argument("--no-login", action="store_true", help="test mode: skip sign-in, everyone is --user (this computer only)")
    p.add_argument("--user", help="with --no-login: who everyone is (required with --no-login)")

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
    p.add_argument("--with-scans", action="store_true", help="also train on confirmed real scans (the held-out scans stay for evaluate-real)")

    p = sub.add_parser("share", help="let another user see or edit your collection")
    p.add_argument("viewer", help="the user to share with")
    p.add_argument("--level", choices=["view", "edit", "none"], default="view", help="'none' removes access")
    p.add_argument("--user", required=True, help="whose collection (required)")

    p = sub.add_parser("demo-users", help="add fake users (demo-ana, demo-ben ...) with collections, to try sharing")
    p.add_argument("--user", required=True, help="the real user they share with (required)")
    p.add_argument("--seed", type=int, default=0, help="random seed for their collections (default: 0)")
    p.add_argument("--remove", action="store_true", help="delete every demo- user, with their cards and shares")
    p = sub.add_parser("backup", help="copy data/collection.db (everyone's collections) to data/backups/")
    p.add_argument("--to", type=Path, help="the folder to put the copy in (default: data/backups/)")
    return parser


# Every command gets the parsed options and the data folder's paths (from --data-dir).
# The value type is `object` because some commands return something (fetch returns
# the new folder, for update to use); main() ignores it.
COMMANDS: dict[str, Callable[[argparse.Namespace, DataPaths], object]] = {
    "fetch": cmd_fetch,
    "validate": cmd_validate,
    "build": cmd_build,
    "index": cmd_index,
    "update": cmd_update,
    "prices": cmd_prices,
    "check-sets": cmd_check_sets,
    "evaluate": cmd_evaluate,
    "evaluate-real": cmd_evaluate_real,
    "figures": cmd_figures,
    "scan": cmd_scan,
    "identify": cmd_identify,
    "collection": cmd_collection,
    "import": cmd_import,
    "key-cards": cmd_key_cards,
    "deck": cmd_deck,
    "remove": cmd_remove,
    "user": cmd_user,
    "share": cmd_share,
    "demo-users": cmd_demo_users,
    "backup": cmd_backup,
    "web": cmd_web,
    "train-detector": cmd_train_detector,
    "train-identifier": cmd_train_identifier,
}


def main(argv: list[str] | None = None) -> int:
    args = make_parser().parse_args(argv)
    try:
        COMMANDS[args.command](args, DataPaths(args.data_dir))
    except PipelineError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:  # Ctrl+C: stop quietly instead of printing a traceback
        print("\nCancelled.", file=sys.stderr)
        return 130  # the usual exit code for "stopped with Ctrl+C"
    return 0

