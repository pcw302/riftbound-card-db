"""Saved scans as data: the cards people confirmed, re-cut from the stored photos.

Used to check a candidate model on photos it never trained on (the held-out half) and,
later, to train on the rest."""

import hashlib
import sqlite3
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image

from riftbound_card_db.collection.db import ConfirmedScanCard, confirmed_scan_cards
from riftbound_card_db.collection.scan import load_photo
from riftbound_card_db.errors import PipelineError
from riftbound_card_db.vision.detect import flatten
from riftbound_card_db.vision.embed import ImageEmbedder
from riftbound_card_db.vision.identify import identify
from riftbound_card_db.vision.index import Index

# Split by scan, never by card: the cards in one photo share lighting, table and camera,
# so putting some in training and some in validation would leak and flatter the score.
VALIDATION_SHARE = 0.2
SPLIT_SEED = 0  # fixed, so the same scans are held out every time


@dataclass
class ScanCrop:
    scan_id: int
    card_id: str  # what the person confirmed
    crop: Image.Image


def load_scan_crops(records: list[ConfirmedScanCard], scans_dir: Path) -> tuple[list[ScanCrop], int]:
    """Re-cut each card from its stored photo. Returns (crops, skipped): a photo that is gone
    (or can't be decoded) is counted, not raised; callers print `skipped N scan card(s): photo missing`."""
    crops: list[ScanCrop] = []
    skipped = 0
    # Records come ordered by scan, so only the current photo is needed: keep just the last
    # one decoded (a 12 MP photo is ~36 MB as an array; keeping them all would grow with use).
    current_file: str | None = None
    photo = np.empty(0)
    for record in records:
        if record.photo_file != current_file:
            current_file = record.photo_file
            try:
                photo = np.asarray(load_photo(scans_dir / record.photo_file)[0].convert("RGB"))
            except PipelineError:  # missing file, or one that can't be decoded: this scan can't be used
                photo = np.empty(0)
        if photo.size == 0:
            skipped += 1
            continue
        crop = flatten(photo, np.array(record.corners, dtype=np.float32))
        crops.append(ScanCrop(record.scan_id, record.chosen_id, crop))
    return crops, skipped


def _hash_fraction(seed: int, scan_id: int) -> float:
    """A fixed number in [0, 1) for this scan and seed."""
    return int(hashlib.sha256(f"{seed}:{scan_id}".encode()).hexdigest(), 16) / 2**256


def split_by_scan(
    crops: list[ScanCrop], share: float = VALIDATION_SHARE, seed: int = SPLIT_SEED
) -> tuple[list[ScanCrop], list[ScanCrop]]:
    """(train, validation), whole scans going to one side.

    Each scan is judged alone: it is validation when its hash fraction is below `share`. That keeps the
    split stable as scans are added: a scan saved after a model was trained can never move an old scan
    from training to validation (which would let a candidate "see" its own validation data and wrongly
    pass the install check). Only the fallback can change, and only while scans are few: with 2 or more
    scans and none chosen, the scan with the smallest hash is held out, so there is always something
    to score; it stops being validation once a scan is chosen by the threshold. One scan: nothing held out."""
    scan_ids = sorted({c.scan_id for c in crops})
    validation_ids = {i for i in scan_ids if _hash_fraction(seed, i) < share}
    if not validation_ids and len(scan_ids) >= 2:
        validation_ids = {min(scan_ids, key=lambda i: _hash_fraction(seed, i))}
    train = [c for c in crops if c.scan_id not in validation_ids]
    validation = [c for c in crops if c.scan_id in validation_ids]
    return train, validation


def scan_split(con: sqlite3.Connection, scans_dir: Path) -> tuple[list[ScanCrop], list[ScanCrop], int]:
    """All confirmed scans, re-cut and split by scan: (train, validation, skipped). Shared by
    `evaluate-real` (scores the validation half) and `train-identifier --with-scans` (trains on the train half)."""
    crops, skipped = load_scan_crops(confirmed_scan_cards(con), scans_dir)
    train, validation = split_by_scan(crops)
    return train, validation, skipped


@dataclass
class ScanBenchmark:
    cards: int  # held-out cards scored
    right: int  # of those, how many the picture search got right
    skipped: int  # confirmed cards (across ALL confirmed scans, not only the held-out ones) left out because their photo is missing


def run_scan_benchmark(validation: list[ScanCrop], index: Index, embedder: ImageEmbedder, skipped: int = 0) -> ScanBenchmark:
    """Picture-only score: the crop is already cut, so no detector and no text reading.
    Right means the confirmed card is among the cards printed with the best matching picture."""
    found = identify([c.crop for c in validation], index, embedder)
    right = sum(1 for c, f in zip(validation, found) if c.card_id in f.best.entry.card_ids)
    return ScanBenchmark(len(validation), right, skipped)
