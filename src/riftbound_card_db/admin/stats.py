"""The admin page's numbers. Pure reads of files and the database: each function returns
None when there is nothing yet, so the page can say "Not run yet" instead of failing.
Nothing here imports torch (the page must load fast and without the models)."""

import csv
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from riftbound_card_db.collection.db import ScanOutcome
from riftbound_card_db.errors import PipelineError
from riftbound_card_db.files import JsonObject, read_json_object
from riftbound_card_db.paths import DataPaths
from riftbound_card_db.vision.index import catalog_sha256  # imports numpy/PIL only; torch stays unloaded

# --- Scans ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ScanStats:
    cards: int
    scans: int
    first_guess_kept: float  # of the cards the person confirmed, the share where the guess was right
    skipped: float  # share of all cards the person skipped
    by_week: list[tuple[str, int, float]]  # (ISO week "2026-W47", cards, first-guess share), oldest first


def first_guess_share(outcomes: list[ScanOutcome]) -> float:
    """Share of confirmed (not skipped) cards whose guess was kept; 0.0 if none were confirmed."""
    confirmed = [o for o in outcomes if o.chosen_id is not None]
    return sum(o.chosen_id == o.predicted_id for o in confirmed) / len(confirmed) if confirmed else 0.0


def scan_stats(outcomes: list[ScanOutcome]) -> ScanStats | None:
    """Summary of how often the app's first guess was kept."""
    if not outcomes:
        return None
    weeks: dict[str, list[ScanOutcome]] = {}
    for outcome in outcomes:
        year, week, _ = datetime.fromisoformat(outcome.scanned_at).isocalendar()
        weeks.setdefault(f"{year}-W{week:02d}", []).append(outcome)
    return ScanStats(
        cards=len(outcomes),
        scans=len({o.scan_id for o in outcomes}),
        first_guess_kept=first_guess_share(outcomes),
        skipped=sum(o.chosen_id is None for o in outcomes) / len(outcomes),
        by_week=[(week, len(rows), first_guess_share(rows)) for week, rows in sorted(weeks.items())],
    )


# --- Files ---------------------------------------------------------------------------------------


def latest_json(folder: Path, pattern: str) -> tuple[Path, JsonObject] | None:
    """The newest matching JSON file (file names start with a UTC stamp, so the last name
    sorted is the newest) and its contents, or None if there is none."""
    files = sorted(folder.glob(pattern)) if folder.is_dir() else []
    if not files:
        return None
    return files[-1], read_json_object(files[-1], (), f"Delete {files[-1]} and run the command that made it again.")


@dataclass(frozen=True)
class RealSummary:
    date: str  # from the file name's UTC stamp, e.g. "2026-11-17"
    found: int  # cards found, at most each photo's own count: a false find doesn't count
    false_finds: int  # things found beyond each photo's card count (not cards)
    expected: int
    right: int  # names right
    labelled: int
    models: list[str]  # file names of the head and detector scored ("none"/"classic" when unused)
    scans: JsonObject | None  # held-out scans score (cards, right, skipped), when measured


def real_summary(file_name: str, data: JsonObject) -> RealSummary:
    """Totals of one `evaluate-real` result file (see evaluate_real.save_real_results)."""
    photos = data.get("photos") or []
    models = data.get("models") or {}
    stamp = file_name[:8]
    date = f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}" if stamp.isdigit() else file_name
    return RealSummary(
        date=date,
        # Per photo, finding more than were there can't make up for a missed card elsewhere:
        # the extra are false finds. (Without per-card outlines this can't tell a false find
        # that hides a miss in the same photo; it is the best the saved counts allow.)
        found=sum(min(p["found_cards"], p["expected_cards"]) for p in photos),
        false_finds=sum(max(p["found_cards"] - p["expected_cards"], 0) for p in photos),
        expected=sum(p["expected_cards"] for p in photos),
        right=sum(p["names_right"] for p in photos),
        labelled=sum(p["labelled"] for p in photos),
        models=[Path(str(models.get(key, "?"))).name for key in ("head", "detector")],
        scans=data.get("scans"),
    )


@dataclass(frozen=True)
class DataStatus:
    sets: list[tuple[str, str, int]]  # (set id, name, cards in the catalog)
    cards: int
    newest_download: str | None  # the newest raw download's fetched_at
    index_matches_catalog: bool


def data_status(paths: DataPaths) -> DataStatus | None:
    """What `update` has built, or None when catalog.db is missing."""
    if not paths.catalog_db.is_file():
        return None
    # Read-only: the admin page must never create or change the catalog. A damaged file is a
    # PipelineError, so the page shows it in the Data section instead of failing as a whole.
    con = sqlite3.connect(f"file:{paths.catalog_db}?mode=ro", uri=True)
    try:
        sets = [(str(i), str(n), int(c)) for i, n, c in con.execute(
            "SELECT s.set_id, s.name, COUNT(c.id) FROM sets s LEFT JOIN cards c ON c.set_id = s.set_id "
            "GROUP BY s.set_id ORDER BY s.published_on DESC, s.set_id")]
    except sqlite3.DatabaseError as e:
        raise PipelineError(f"{paths.catalog_db} isn't a readable database ({e}).",
                            "Rebuild it with `uv run riftbound-card-db update` (it holds no user data).") from e
    finally:
        con.close()
    newest = latest_json(paths.raw, "*/manifest.json")
    fetched = newest[1].get("fetched_at") if newest else None
    return DataStatus(sets, sum(c for _, _, c in sets), str(fetched) if fetched else None, index_matches(paths))


def index_matches(paths: DataPaths) -> bool:
    """True when the search index was built from the current catalog (compares hashes
    only; the embeddings are not loaded)."""
    manifest_path = paths.index / "manifest.json"
    if not manifest_path.is_file():
        return False
    try:
        manifest = read_json_object(manifest_path, ("catalog_sha256",), "Run `uv run riftbound-card-db index`.")
        return bool(manifest["catalog_sha256"] == catalog_sha256(paths.catalog_db))
    except PipelineError:
        return False  # unreadable or foreign: the page just shows the index as out of date


def detector_curve(results_csv: Path) -> list[tuple[int, float]] | None:
    """(epoch, mAP50-95) per training epoch from Ultralytics' results.csv, or None."""
    if not results_csv.is_file():
        return None
    curve: list[tuple[int, float]] = []
    with results_csv.open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            row = {key.strip(): value for key, value in row.items()}  # Ultralytics pads its headers
            curve.append((int(float(row["epoch"])), float(row["metrics/mAP50-95(B)"])))
    return curve or None
