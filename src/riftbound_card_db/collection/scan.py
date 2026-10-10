"""Scan a photo: find and identify every card, let the user confirm each one, save.

The steps are separate functions so the command line (now) and the web app
(step 6) can share them and only differ in how they ask the user:
  load_photo -> scan_photo -> review (interactive or automatic) -> save_reviewed_scan
"""

import hashlib
import io
import json
import shutil
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageOps
from pillow_heif import register_heif_opener

from riftbound_card_db.catalog.lookup import CardInfo, card_details
from riftbound_card_db.collection.db import ScanCardRecord, save_scan
from riftbound_card_db.errors import PipelineError
from riftbound_card_db.vision.detect import CardDetector, Detection
from riftbound_card_db.vision.embed import ImageEmbedder
from riftbound_card_db.vision.identify import Identification, identify
from riftbound_card_db.vision.index import Index

register_heif_opener()  # lets Pillow open iPhone HEIC photos

PHOTO_TIPS = (
    "Lay the cards flat on a plain table, not touching each other, with some table visible "
    "around them, and avoid strong glare. Then take the photo again."
)


def load_photo(path: Path) -> tuple[Image.Image, bytes]:
    """The photo, turned the right way up, plus its original bytes (kept as a record of the scan)."""
    if not path.is_file():
        raise PipelineError(f"{path} does not exist.", "Check the path. Windows files are under /mnt/c/Users/...")
    data = path.read_bytes()
    try:
        image = Image.open(io.BytesIO(data))
        image.load()
    except (OSError, ValueError) as e:  # Pillow raises these for files that aren't (complete) images
        raise PipelineError(f"Couldn't read {path} as an image ({e}).", "Use a JPG, PNG or HEIC photo.") from e
    # Phones often save a photo sideways plus a note saying "rotate me"; apply that note.
    return ImageOps.exif_transpose(image).convert("RGB"), data


@dataclass
class Candidate:
    card: CardInfo
    score: float


@dataclass
class ScannedCard:
    detection: Detection
    identification: Identification
    candidates: list[Candidate]  # every printing in the top matches, best first

    @property
    def needs_confirmation(self) -> bool:
        return self.identification.needs_confirmation


def scan_photo(
    photo: Image.Image, index: Index, embedder: ImageEmbedder, catalog_db: Path, detector: CardDetector
) -> list[ScannedCard]:
    """Find and identify every card. Raises PipelineError if there are none."""
    detections = detector.detect(photo)
    if not detections:
        raise PipelineError("No cards were found in the photo.", PHOTO_TIPS)
    results = identify([d.crop for d in detections], index, embedder)
    details = card_details(catalog_db, [c for r in results for m in r.matches for c in m.entry.card_ids])

    scanned = []
    for detection, result in zip(detections, results):
        candidates: list[Candidate] = []
        for match in result.matches:
            # One image can belong to several printings (e.g. normal and "(Metal)"): list each.
            for card_id in match.entry.card_ids:
                if card_id in details and all(c.card.id != card_id for c in candidates):
                    candidates.append(Candidate(details[card_id], match.score))
        scanned.append(ScannedCard(detection, result, candidates))
    return scanned


# A review decides, for each scanned card, which card id to add (None = skip it).
Decisions = list[str | None]


def review_automatically(cards: list[ScannedCard]) -> Decisions:
    """Accept confident matches, skip the ones that need confirmation. For scripts and tests."""
    return [None if c.needs_confirmation or not c.candidates else c.candidates[0].card.id for c in cards]


def review_interactively(
    cards: list[ScannedCard],
    ask: Callable[[str], str],
    show: Callable[[str], None],
    search: Callable[[str], list[CardInfo]],
) -> Decisions:
    """Ask the user about each card. ask/show/search are passed in so tests can fake them."""
    decisions: Decisions = []
    for n, card in enumerate(cards, 1):
        options = card.candidates
        show(f"\nCard {n} of {len(cards)}" + ("  (not sure, please check)" if card.needs_confirmation else ""))
        while True:
            for i, option in enumerate(options, 1):
                score = f"  {option.score:.2f}" if option in card.candidates else ""
                show(f"  {i}. {option.card.label()}{score}")
            answer = ask("Enter = 1, a number = that card, s = skip, or type a name to search: ").strip()
            if answer == "" and options:
                decisions.append(options[0].card.id)
                break
            if answer.isdigit() and 1 <= int(answer) <= len(options):
                decisions.append(options[int(answer) - 1].card.id)
                break
            if answer.lower() == "s":
                decisions.append(None)
                break
            found = search(answer) if answer else []
            if not found:
                show(f"  No card name contains {answer!r}. Try part of the name, e.g. 'jinx'.")
                continue
            options = [Candidate(info, 0.0) for info in found]
            show(f"  Cards matching {answer!r}:")
    return decisions


def save_reviewed_scan(
    con: sqlite3.Connection,
    viewer_id: int,
    owner_id: int,
    photo_bytes: bytes,
    photo_suffix: str,
    scans_dir: Path,
    cards: list[ScannedCard],
    decisions: Decisions,
) -> int:
    """Keep a copy of the photo and record the scan; chosen cards are added to the collection."""
    if len(decisions) != len(cards):
        raise ValueError("one decision per scanned card is required")
    scans_dir.mkdir(parents=True, exist_ok=True)
    photo_file = scans_dir / (hashlib.sha256(photo_bytes).hexdigest() + photo_suffix.lower())
    if not photo_file.exists():  # named by content, so the same photo is only stored once
        tmp = photo_file.with_suffix(".tmp")
        tmp.write_bytes(photo_bytes)
        shutil.move(tmp, photo_file)
    records = [
        ScanCardRecord(
            corners=json.dumps(card.detection.corners.round(1).tolist()),
            predicted_id=card.candidates[0].card.id if card.candidates else "",
            predicted_score=card.identification.best.score,
            chosen_id=decision,
        )
        for card, decision in zip(cards, decisions)
    ]
    return save_scan(con, viewer_id, owner_id, photo_file.name, records)
