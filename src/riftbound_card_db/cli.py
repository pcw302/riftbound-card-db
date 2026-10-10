"""Command-line entry point: `uv run riftbound-card-db <command>`."""

import argparse
import sys
from pathlib import Path

from riftbound_card_db.catalog.build import build_db
from riftbound_card_db.catalog.checks import validate_raw
from riftbound_card_db.catalog.fetch import fetch_catalog
from riftbound_card_db.errors import PipelineError


def latest_raw_dir(data_dir: Path) -> Path:
    raw_root = data_dir / "raw"
    folders = sorted(p for p in raw_root.glob("*") if p.is_dir()) if raw_root.is_dir() else []
    if not folders:
        raise PipelineError(
            f"No downloaded data found in {raw_root}.",
            "Run `uv run riftbound-card-db fetch` (or `update --source snapshot` to work offline).",
        )
    return folders[-1]  # folder names are UTC timestamps, so the last one is the newest


def resolve_raw_dir(args) -> Path:
    if args.raw:
        return Path(args.raw)
    return latest_raw_dir(args.data_dir)


def cmd_fetch(args) -> Path:
    print("Downloading cards and sets from the Riftcodex API...")
    raw_dir = fetch_catalog(args.data_dir / "raw")
    print(f"Saved to {raw_dir}")
    return raw_dir


def cmd_validate(args, raw_dir: Path | None = None):
    raw_dir = raw_dir or resolve_raw_dir(args)
    print(f"Validating {raw_dir}...")
    catalog = validate_raw(raw_dir)
    for warning in catalog.warnings:
        print(warning)
    print(f"OK: {len(catalog.cards)} cards in {len(catalog.sets)} sets.")
    return catalog


def cmd_build(args, raw_dir: Path | None = None) -> None:
    catalog = cmd_validate(args, raw_dir)
    db_path = args.data_dir / "catalog.db"
    build_db(catalog, db_path)
    print(f"Built {db_path}")


def cmd_update(args) -> None:
    if args.source == "snapshot":
        raw_dir = args.data_dir / "snapshot"
        print(f"Using the committed offline snapshot in {raw_dir}")
    else:
        raw_dir = cmd_fetch(args)
    cmd_build(args, raw_dir)


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="riftbound-card-db", description="Riftbound card scanner and collection.")
    parser.add_argument("--data-dir", type=Path, default=Path("data"), help="where data is stored (default: data/)")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("fetch", help="download the card catalog into data/raw/<timestamp>/")
    for name, help_text in (("validate", "check a downloaded catalog"), ("build", "validate and build data/catalog.db")):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--raw", help="raw folder to use (default: newest in data/raw/)")
    p = sub.add_parser("update", help="fetch, validate and build in one step")
    p.add_argument(
        "--source", choices=["api", "snapshot"], default="api",
        help="'snapshot' uses the committed copy in data/snapshot/ (works offline)",
    )
    return parser


COMMANDS = {"fetch": cmd_fetch, "validate": cmd_validate, "build": cmd_build, "update": cmd_update}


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
