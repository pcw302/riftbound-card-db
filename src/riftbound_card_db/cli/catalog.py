"""Catalog commands: fetch, validate, build, index, update and prices."""

import argparse
import sqlite3
import time
from pathlib import Path

from riftbound_card_db.catalog.build import build_db
from riftbound_card_db.catalog.checks import Catalog, validate_raw
from riftbound_card_db.catalog.fetch import api_set_ids, fetch_catalog, make_client
from riftbound_card_db.catalog.images import download_images, make_thumbnails
from riftbound_card_db.catalog import supplement
from riftbound_card_db.catalog.prices import ProductMatches, build_prices, fetch_prices
from riftbound_card_db.errors import PipelineError
from riftbound_card_db.paths import DataPaths
from riftbound_card_db.vision.index import build_index


def latest_raw_dir(paths: DataPaths) -> Path:
    raw_root = paths.raw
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


def resolve_raw_dir(args: argparse.Namespace, paths: DataPaths) -> Path:
    if args.raw:
        return Path(args.raw)
    return latest_raw_dir(paths)


def cmd_fetch(args: argparse.Namespace, paths: DataPaths) -> Path:
    """Riftcodex, then RiftHunt's cards for the sets Riftcodex lacks (catalog/supplement.py).
    With --keep-riftcodex (or `update --source supplement`), Riftcodex isn't asked: its files
    are copied from the newest raw folder, for when it can't be reached."""
    if getattr(args, "keep_riftcodex", False) or getattr(args, "source", "") == "supplement":
        base = latest_raw_dir(paths)
        print(f"Not asking Riftcodex: copying its files from {base}")
        raw_dir = supplement.copy_riftcodex_files(base, paths.raw)
    else:
        print("Downloading cards and sets from the Riftcodex API...")
        raw_dir = fetch_catalog(paths.raw)
    print(f"Downloading RiftHunt's catalogue for sets Riftcodex lacks ({', '.join(supplement.SUPPLEMENT_SETS)})...")
    # Looked up at call time, so a test can swap in a fake RiftHunt.
    supplement.save_supplement(raw_dir, supplement.fetch_supplement(supplement.make_supplement_client()))
    print(f"Saved to {raw_dir}")
    return raw_dir


def cmd_validate(args: argparse.Namespace, paths: DataPaths, raw_dir: Path | None = None) -> Catalog:
    raw_dir = raw_dir or resolve_raw_dir(args, paths)
    print(f"Validating {raw_dir}...")
    catalog = validate_raw(raw_dir)
    for warning in catalog.warnings:
        print(warning)
    print(f"OK: {len(catalog.cards)} cards in {len(catalog.sets)} sets.")
    return catalog


def cmd_build(args: argparse.Namespace, paths: DataPaths, raw_dir: Path | None = None) -> None:
    catalog = cmd_validate(args, paths, raw_dir)
    db_path = paths.catalog_db
    build_db(catalog, db_path, allow_shrink=args.allow_shrink)
    print(f"Built {db_path}")


def cmd_index(args: argparse.Namespace, paths: DataPaths) -> None:
    catalog_db = paths.catalog_db
    print("Downloading card images (only ones not already saved)...")
    downloaded = download_images(catalog_db, paths.images)
    print(f"Downloaded {downloaded} new image(s).")
    print(f"Made {make_thumbnails(paths.images, paths.thumbs)} new thumbnail(s) for the card grids.")
    print("Updating the search index (the first run loads the CLIP model and embeds every card)...")
    embedded = build_index(catalog_db, paths.images, paths.index)
    print(f"Embedded {embedded} new image(s). Index is up to date.")


def cmd_update(args: argparse.Namespace, paths: DataPaths) -> None:
    start = time.perf_counter()
    if args.source == "snapshot":
        raw_dir = paths.snapshot
        print(f"Using the committed offline snapshot in {raw_dir}")
    else:
        raw_dir = cmd_fetch(args, paths)
    cmd_build(args, paths, raw_dir)
    if not args.catalog_only:
        cmd_index(args, paths)
    if not args.no_prices and args.source != "snapshot":  # the snapshot source is for offline runs
        cmd_prices(args, paths)
    print(f"Done in {time.perf_counter() - start:.0f} s.")


def cmd_prices(args: argparse.Namespace, paths: DataPaths) -> None:
    print("Downloading TCGplayer prices from tcgcsv.com...")
    raw_dir = fetch_prices(paths.raw_prices)
    # The catalog is used to fill in TCGplayer ids it lacks; without one, prices still build.
    catalog_db = paths.catalog_db if paths.catalog_db.is_file() else None
    built = build_prices(raw_dir, paths.prices_db, allow_shrink=args.allow_shrink, catalog_db=catalog_db)
    print(f"Saved {built.prices} prices to {paths.prices_db} (raw files in {raw_dir}).")
    report_product_matches(built.matches)


SHOW_UNMATCHED = 10  # cards listed by name; the rest are counted


def report_product_matches(matches: ProductMatches) -> None:
    """Say which TCGplayer ids were filled in, and which cards still have none (they show "no price")."""
    if matches.filled:
        print(f"Found TCGplayer ids for {len(matches.filled)} card(s) the catalog had none for (same set and printed number).")
    if not matches.unmatched:
        return
    print(f"{len(matches.unmatched)} card(s) still have no TCGplayer id, so no price:")
    for miss in matches.unmatched[:SHOW_UNMATCHED]:
        print(f"  {miss.card.riftbound_id}  {miss.card.name}: {miss.reason}")
    if len(matches.unmatched) > SHOW_UNMATCHED:
        print(f"  ... and {len(matches.unmatched) - SHOW_UNMATCHED} more.")
    print("  Usually TCGplayer hasn't listed them yet; the next `prices` run tries again.")


def cmd_check_sets(args: argparse.Namespace, paths: DataPaths) -> None:
    """Say whether the API lists sets the catalog lacks. The only place (besides fetch) that asks the API."""
    if not paths.catalog_db.is_file():
        raise PipelineError(f"No catalog found at {paths.catalog_db}.", "Run `uv run riftbound-card-db update` first.")
    con = sqlite3.connect(paths.catalog_db)
    try:
        ours = {str(i) for (i,) in con.execute("SELECT set_id FROM sets")}
    finally:
        con.close()
    # make_client is looked up here at call time, so a test can swap in a fake API.
    with make_client() as client:
        theirs = api_set_ids(client)
    new = sorted(set(theirs) - ours)
    gone = sorted(ours - set(theirs))
    if new:
        named = ", ".join(f"{i} ({theirs[i]})" for i in new)
        print(f"New in the API: {named}. Run `update` (or Update on the admin page) to add them.")
    else:
        print(f"No new sets: the catalog has all {len(ours)}.")
    if gone:
        print(f"In the catalog but no longer listed by the API: {', '.join(gone)}.")
