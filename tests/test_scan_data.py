"""Saved scans as data: re-cutting card crops from stored photos, the split by scan, the scan benchmark."""

import io
from pathlib import Path

import numpy as np
from PIL import Image

from conftest import HalvesEmbedder, fake_card, make_card, write_raw
from riftbound_card_db.admin.scan_data import (
    ScanCrop,
    load_scan_crops,
    run_scan_benchmark,
    split_by_scan,
)
from riftbound_card_db.catalog.build import build_db
from riftbound_card_db.catalog.checks import validate_raw
from riftbound_card_db.collection import db
from riftbound_card_db.vision.detect import OUTPUT_SIZE
from riftbound_card_db.vision.index import Entry, Index

COLOURS = [(200, 40, 40), (40, 160, 60), (50, 70, 200)]
CORNERS = "[[0, 0], [371, 0], [371, 519], [0, 519]]"  # the whole fake card


def saved_scan(tmp_path: Path, colour: tuple[int, int, int], card_id: str = "c1") -> tuple[Path, "db.sqlite3.Connection"]:
    """One scan of a photo that is just a fake card; returns (scans folder, connection)."""
    cards = [make_card(n) for n in (1, 2, 3)]
    catalog_db = tmp_path / "catalog.db"
    if not catalog_db.exists():
        build_db(validate_raw(write_raw(tmp_path / "raw", cards)), catalog_db)
    scans_dir = tmp_path / "scans"
    scans_dir.mkdir(exist_ok=True)
    buffer = io.BytesIO()
    fake_card(colour).save(buffer, "PNG")
    photo_file = f"{colour[0]}.png"
    (scans_dir / photo_file).write_bytes(buffer.getvalue())
    con = db.connect(tmp_path / "collection.db")
    me = db.user_id(con, "me")
    record = db.ScanCardRecord(CORNERS, card_id, 0.9, card_id)
    db.save_scan(con, me, me, photo_file, [record], catalog_db)
    return scans_dir, con


def test_crop_is_recut_from_corners(tmp_path: Path) -> None:
    scans_dir, con = saved_scan(tmp_path, COLOURS[0])
    crops, skipped = load_scan_crops(db.confirmed_scan_cards(con), scans_dir)
    assert skipped == 0 and len(crops) == 1
    assert crops[0].card_id == "c1" and crops[0].crop.size == OUTPUT_SIZE
    middle = np.asarray(crops[0].crop)[200:300, 100:250].reshape(-1, 3).mean(axis=0)
    assert np.abs(middle - np.array(COLOURS[0])).max() < 10


def test_missing_photo_is_counted(tmp_path: Path) -> None:
    scans_dir, con = saved_scan(tmp_path, COLOURS[0])
    for photo in scans_dir.iterdir():
        photo.unlink()
    assert load_scan_crops(db.confirmed_scan_cards(con), scans_dir) == ([], 1)


def test_split_is_by_scan_and_seeded() -> None:
    blank = Image.new("RGB", (4, 4))
    crops = [ScanCrop(scan, "c1", blank) for scan in range(10) for _ in range(3)]
    train, validation = split_by_scan(crops)
    assert {c.scan_id for c in validation}.isdisjoint({c.scan_id for c in train})
    assert len({c.scan_id for c in validation}) == 2 and len(validation) == 6
    assert split_by_scan(crops) == (train, validation)
    assert {c.scan_id for c in split_by_scan(crops, seed=1)[1]} != {c.scan_id for c in validation}
    assert split_by_scan(crops[:3])[1] == []  # one scan: nothing to hold out
    assert len(split_by_scan(crops[:6])[1]) == 3  # two scans: one is held out


def test_run_scan_benchmark() -> None:
    entries = [Entry("c1.jpg", ["c1"], False), Entry("c2.jpg", ["c2"], False), Entry("c3.jpg", ["c3"], False)]
    index = Index(embeddings=HalvesEmbedder().embed([fake_card(c) for c in COLOURS]), entries=entries)
    crops = [ScanCrop(i, f"c{i + 1}", fake_card(c)) for i, c in enumerate(COLOURS)]
    result = run_scan_benchmark(crops, index, HalvesEmbedder())
    assert (result.cards, result.right, result.skipped) == (3, 3, 0)
    wrong = [ScanCrop(0, "c2", fake_card(COLOURS[0]))]
    assert run_scan_benchmark(wrong, index, HalvesEmbedder()).right == 0
