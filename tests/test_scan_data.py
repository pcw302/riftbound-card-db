"""Saved scans as data: re-cutting card crops from stored photos, the split by scan, the scan benchmark."""

import io
from pathlib import Path

import numpy as np
from PIL import Image

from conftest import HalvesEmbedder, fake_card, make_card, write_raw
from riftbound_card_db.admin.scan_data import (
    SPLIT_SEED,
    VALIDATION_SHARE,
    ScanCrop,
    _hash_fraction,
    load_scan_crops,
    run_scan_benchmark,
    scan_split,
    split_by_photo,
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


def scans_of_three(ids: range) -> list[ScanCrop]:
    """Three cards per scan; scan n is a scan of photo "n.jpg"."""
    blank = Image.new("RGB", (4, 4))
    return [ScanCrop(scan, "c1", blank, f"{scan}.jpg") for scan in ids for _ in range(3)]


def photos(crops: list[ScanCrop]) -> set[str]:
    return {c.photo_file for c in crops}


def test_split_is_by_photo_and_seeded() -> None:
    crops = scans_of_three(range(40))
    train, validation = split_by_photo(crops)
    assert validation and train
    assert photos(validation).isdisjoint(photos(train))
    assert len(train) + len(validation) == len(crops)
    assert len(validation) % 3 == 0  # whole photos only
    assert split_by_photo(crops) == (train, validation)
    assert photos(split_by_photo(crops, seed=1)[1]) != photos(validation)


def test_two_scans_of_one_photo_land_on_the_same_side() -> None:
    """Photos are stored by content, so scanning a photo twice gives two scan ids for one file:
    one in training and one in validation would score the model on a photo it trained on."""
    blank = Image.new("RGB", (4, 4))
    for count in range(2, 30):
        crops = scans_of_three(range(count))
        crops += [ScanCrop(1000 + i, "c1", blank, f"{i}.jpg") for i in range(count)]  # every photo scanned again
        train, validation = split_by_photo(crops)
        assert validation and photos(validation).isdisjoint(photos(train))
        assert {c.scan_id for c in validation} == {s for s in range(count) if f"{s}.jpg" in photos(validation)} | {
            1000 + i for i in range(count) if f"{i}.jpg" in photos(validation)}


def test_split_with_one_or_two_photos() -> None:
    assert split_by_photo(scans_of_three(range(1)))[1] == []  # one photo: nothing to hold out
    train, validation = split_by_photo(scans_of_three(range(2)), share=0.0)  # nobody chosen: fallback
    assert len(validation) == 3 and len(train) == 3
    blank = Image.new("RGB", (4, 4))
    same_photo = [ScanCrop(1, "c1", blank, "a.jpg"), ScanCrop(2, "c1", blank, "a.jpg")]
    assert split_by_photo(same_photo, share=0.0) == (same_photo, [])  # two scans, one photo: no fallback pick


def test_adding_photos_never_moves_a_validation_photo_into_training() -> None:
    previous: set[str] = set()
    for count in range(2, 60):
        validation = photos(split_by_photo(scans_of_three(range(count)))[1])
        chosen = {p for p in previous if _hash_fraction(SPLIT_SEED, p) < VALIDATION_SHARE}  # not the fallback pick
        assert chosen <= validation
        # Once the threshold picks anything, the fallback is no longer used.
        assert all(_hash_fraction(SPLIT_SEED, p) < VALIDATION_SHARE for p in validation) or len(validation) == 1
        previous = validation


def test_run_scan_benchmark() -> None:
    entries = [Entry("c1.jpg", ["c1"], False), Entry("c2.jpg", ["c2"], False), Entry("c3.jpg", ["c3"], False)]
    index = Index(embeddings=HalvesEmbedder().embed([fake_card(c) for c in COLOURS]), entries=entries)
    crops = [ScanCrop(i, f"c{i + 1}", fake_card(c), f"{i}.png") for i, c in enumerate(COLOURS)]
    result = run_scan_benchmark(crops, index, HalvesEmbedder())
    assert (result.cards, result.right, result.skipped) == (3, 3, 0)
    wrong = [ScanCrop(0, "c2", fake_card(COLOURS[0]), "0.png")]
    assert run_scan_benchmark(wrong, index, HalvesEmbedder()).right == 0


def test_scans_of_labelled_real_photos_are_left_out(tmp_path: Path) -> None:
    """The labelled real photos are the test set: a scan of one must not train or validate."""
    scans_dir, con = saved_scan(tmp_path, COLOURS[0])
    saved_scan(tmp_path, COLOURS[1])
    real_photos = tmp_path / "real_photos"
    assert scan_split(con, scans_dir, real_photos).excluded == 0  # no folder, no labels: nothing left out
    real_photos.mkdir()
    test_photo = (scans_dir / f"{COLOURS[0][0]}.png").read_bytes()
    (real_photos / "IMG_1.png").write_bytes(test_photo)
    assert scan_split(con, scans_dir, real_photos).excluded == 0  # no labels.json: nothing left out
    (real_photos / "labels.json").write_text('{"IMG_1.png": {"cards": ["Card 1"]}}')
    # store_photo names a scan's photo by its sha256: rename the stored file the way it would be.
    from riftbound_card_db.files import sha256_of

    stored = f"{sha256_of(real_photos / 'IMG_1.png')}.png"
    (scans_dir / f"{COLOURS[0][0]}.png").rename(scans_dir / stored)
    with con:
        con.execute("UPDATE scans SET photo_file = ? WHERE photo_file = ?", (stored, f"{COLOURS[0][0]}.png"))
    split = scan_split(con, scans_dir, real_photos)
    assert split.excluded == 1 and split.skipped == 0
    assert stored not in photos(split.train + split.validation)
    assert photos(split.train + split.validation) == {f"{COLOURS[1][0]}.png"}
