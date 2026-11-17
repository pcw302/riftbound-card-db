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
from riftbound_card_db.files import sha256_of
from riftbound_card_db.vision.detect import flatten
from riftbound_card_db.vision.embed import ImageEmbedder
from riftbound_card_db.vision.identify import identify
from riftbound_card_db.vision.index import Index

# Split by photo, never by card: the cards in one photo share lighting, table and camera,
# so putting some in training and some in validation would leak and flatter the score.
# By photo rather than by scan: photos are stored by their sha256 (collection/scan.py::
# store_photo), so scanning the same photo twice gives two scans of one photo file.
VALIDATION_SHARE = 0.2
SPLIT_SEED = 0  # fixed, so the same photos are held out every time


@dataclass
class ScanCrop:
    scan_id: int  # kept for reporting; the split goes by photo_file
    card_id: str  # what the person confirmed
    crop: Image.Image
    photo_file: str  # the stored photo it was cut from (named by the photo's sha256)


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
        crops.append(ScanCrop(record.scan_id, record.chosen_id, crop, record.photo_file))
    return crops, skipped


def _hash_fraction(seed: int, photo_file: str) -> float:
    """A fixed number in [0, 1) for this photo and seed."""
    return int(hashlib.sha256(f"{seed}:{photo_file}".encode()).hexdigest(), 16) / 2**256


def split_by_photo(
    crops: list[ScanCrop], share: float = VALIDATION_SHARE, seed: int = SPLIT_SEED
) -> tuple[list[ScanCrop], list[ScanCrop]]:
    """(train, validation), every crop of one photo going to the same side (even across scans).

    Each photo is judged alone: it is validation when its hash fraction is below `share`. That keeps the
    split stable as scans are added: a photo scanned after a model was trained can never move an old photo
    from training to validation (which would let a candidate "see" its own validation data and wrongly
    pass the install check). Only the fallback can change, and only while photos are few: with 2 or more
    photos and none chosen, the photo with the smallest hash is held out, so there is always something
    to score; it stops being validation once a photo is chosen by the threshold. With one photo the
    fallback holds nothing out."""
    photo_files = sorted({c.photo_file for c in crops})
    validation_files = {f for f in photo_files if _hash_fraction(seed, f) < share}
    if not validation_files and len(photo_files) >= 2:
        validation_files = {min(photo_files, key=lambda f: _hash_fraction(seed, f))}
    train = [c for c in crops if c.photo_file not in validation_files]
    validation = [c for c in crops if c.photo_file in validation_files]
    return train, validation


@dataclass
class ScanSplit:
    train: list[ScanCrop]
    validation: list[ScanCrop]
    skipped: int  # confirmed cards whose photo is missing or unreadable
    excluded: int  # confirmed cards from a labelled real photo (the test set), left out


def real_photo_hashes(real_photos: Path) -> set[str]:
    """sha256 of every photo listed in real_photos/labels.json: a scan stored under one of these
    names (store_photo names by sha256) is a scan of a test photo. No labels file: none."""
    from riftbound_card_db.vision.evaluate_real import read_labels  # loud on a damaged labels.json

    if not (real_photos / "labels.json").is_file():
        return set()
    return {sha256_of(real_photos / name) for name in read_labels(real_photos)}


def scan_split(con: sqlite3.Connection, scans_dir: Path, real_photos: Path) -> ScanSplit:
    """All confirmed scans, re-cut and split by photo. Shared by `evaluate-real` (scores the
    validation half) and `train-identifier --with-scans` (trains on the train half).

    Scans of the labelled real photos are left out of both halves: those photos are the test
    set, and a model trained on them would pass the install check by memory."""
    test_set = real_photo_hashes(real_photos)
    records = confirmed_scan_cards(con)
    kept = [r for r in records if Path(r.photo_file).stem not in test_set]
    crops, skipped = load_scan_crops(kept, scans_dir)
    train, validation = split_by_photo(crops)
    return ScanSplit(train, validation, skipped, len(records) - len(kept))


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
