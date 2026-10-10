"""Command-line entry point: `uv run riftbound-card-db <command>`."""

import argparse
import sys
import time
from collections.abc import Callable
from pathlib import Path

from riftbound_card_db.catalog.build import build_db
from riftbound_card_db.catalog.checks import Catalog, validate_raw
from riftbound_card_db.catalog.fetch import fetch_catalog
from riftbound_card_db.catalog.images import download_images
from riftbound_card_db.errors import PipelineError
from riftbound_card_db.vision.embed import Embedder
from riftbound_card_db.vision.evaluate import (
    format_report,
    format_scene_report,
    run_benchmark,
    run_scene_benchmark,
    save_results,
)
from riftbound_card_db.vision.index import build_index, load_index


def latest_raw_dir(data_dir: Path) -> Path:
    raw_root = data_dir / "raw"
    folders = sorted(p for p in raw_root.glob("*") if p.is_dir()) if raw_root.is_dir() else []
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
    build_db(catalog, db_path)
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
    print(f"Done in {time.perf_counter() - start:.0f} s.")


def cmd_evaluate(args: argparse.Namespace) -> None:
    catalog_db = args.data_dir / "catalog.db"
    index = load_index(catalog_db, args.data_dir / "index")
    embedder = Embedder()
    print(f"Simulating {args.samples} single-card photos (seed {args.seed}) and identifying them...")
    single = run_benchmark(catalog_db, args.data_dir / "images", index, embedder, args.samples, args.seed)
    print(format_report(single))
    print(f"\nSimulating {args.photos} photos of several cards (seed {args.seed}), detecting and identifying...")
    scenes = run_scene_benchmark(args.data_dir / "images", index, embedder, args.photos, args.seed)
    print(format_scene_report(scenes))
    print(f"\nSaved to {save_results(single, scenes, args.data_dir / 'benchmarks')}")


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="riftbound-card-db", description="Riftbound card scanner and collection.")
    parser.add_argument("--data-dir", type=Path, default=Path("data"), help="where data is stored (default: data/)")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("fetch", help="download the card catalog into data/raw/<timestamp>/")
    for name, help_text in (("validate", "check a downloaded catalog"), ("build", "validate and build data/catalog.db")):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--raw", help="raw folder to use (default: newest in data/raw/)")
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
    p = sub.add_parser("evaluate", help="measure detection and identification accuracy on simulated photos")
    p.add_argument("--samples", type=int, default=300, help="number of simulated photos (default: 300)")
    p.add_argument("--photos", type=int, default=40, help="number of simulated multi-card photos (default: 40)")
    p.add_argument("--seed", type=int, default=0, help="random seed; the same seed gives the same photos")
    return parser


COMMANDS: dict[str, Callable[[argparse.Namespace], object]] = {
    "fetch": cmd_fetch,
    "validate": cmd_validate,
    "build": cmd_build,
    "index": cmd_index,
    "update": cmd_update,
    "evaluate": cmd_evaluate,
}


def main(argv: list[str] | None = None) -> int:
    args = make_parser().parse_args(argv)
    try:
        COMMANDS[args.command](args)
    except PipelineError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
