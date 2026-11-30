"""Scanning a photo end to end, with generated cards and a fake embedder."""

import sqlite3
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from conftest import HalvesEmbedder, fake_card, make_card, write_raw
from riftbound_card_db.catalog.build import build_db
from riftbound_card_db.catalog.checks import validate_raw
from riftbound_card_db.catalog.lookup import CardInfo, search_by_name
from riftbound_card_db.collection import db, scan
from riftbound_card_db.collection.scan import (
    draw_outlines,
    Decisions,
    ScannedCard,
    load_photo,
    review_automatically,
    review_interactively,
    save_reviewed_scan,
    scan_photo,
)
from riftbound_card_db.errors import PipelineError
from riftbound_card_db.vision.detect import ClassicDetector
from riftbound_card_db.vision.index import Entry, Index
from riftbound_card_db.vision.synthetic import simulate_scene

COLOURS = [(200, 40, 40), (40, 160, 60), (50, 70, 200)]


@pytest.fixture
def catalog_db(tmp_path: Path) -> Path:
    cards = [make_card(1, name="Red Knight"), make_card(2, name="Green Wisp"), make_card(3, name="Blue Golem")]
    path = tmp_path / "catalog.db"
    build_db(validate_raw(write_raw(tmp_path / "raw", cards)), path)
    return path


@pytest.fixture
def index() -> Index:
    images = [fake_card(c) for c in COLOURS]
    entries = [Entry(f"c{n}.jpg", [f"c{n}"], False) for n in (1, 2, 3)]
    return Index(embeddings=HalvesEmbedder().embed(images), entries=entries)


@pytest.fixture
def scanned(catalog_db: Path, index: Index) -> list[ScannedCard]:
    photo, _ = simulate_scene([fake_card(c) for c in COLOURS], np.random.default_rng(3), light_table=True)
    return scan_photo(photo, index, HalvesEmbedder(), catalog_db, ClassicDetector())


def test_scan_finds_and_names_every_card(scanned: list[ScannedCard]) -> None:
    assert len(scanned) == 3
    assert sorted(card.candidates[0].card.name for card in scanned) == ["Blue Golem", "Green Wisp", "Red Knight"]


def test_photo_without_cards_gives_tips(catalog_db: Path, index: Index) -> None:
    empty, _ = simulate_scene([], np.random.default_rng(0), light_table=True)
    with pytest.raises(PipelineError, match="No card was detected") as exc:
        scan_photo(empty, index, HalvesEmbedder(), catalog_db, ClassicDetector())
    assert "not touching" in exc.value.fix


def test_low_picture_scores_count_as_no_card(catalog_db: Path, index: Index, monkeypatch: pytest.MonkeyPatch) -> None:
    photo, _ = simulate_scene([fake_card(c) for c in COLOURS], np.random.default_rng(3), light_table=True)
    scores = sorted(card.identification.best.score
                    for card in scan_photo(photo, index, HalvesEmbedder(), catalog_db, ClassicDetector()))
    # Between the lowest and the next: only the worst match is dropped.
    monkeypatch.setattr(scan, "NO_CARD_BELOW", (scores[0] + scores[1]) / 2)
    assert len(scan_photo(photo, index, HalvesEmbedder(), catalog_db, ClassicDetector())) == 2
    monkeypatch.setattr(scan, "NO_CARD_BELOW", 2.0)  # above any similarity: nothing is a card
    with pytest.raises(PipelineError, match="No card was detected in the photo. Please try again.") as exc:
        scan_photo(photo, index, HalvesEmbedder(), catalog_db, ClassicDetector())
    assert "not touching" in exc.value.fix


def test_load_photo_errors(tmp_path: Path) -> None:
    with pytest.raises(PipelineError, match="does not exist"):
        load_photo(tmp_path / "missing.jpg")
    (tmp_path / "notes.jpg").write_text("not a photo")
    with pytest.raises(PipelineError, match="Couldn't read") as exc:
        load_photo(tmp_path / "notes.jpg")
    assert "JPG, PNG or HEIC" in exc.value.fix


def test_load_photo_applies_phone_rotation(tmp_path: Path) -> None:
    image = Image.new("RGB", (40, 20))
    exif = image.getexif()
    exif[0x0112] = 6  # EXIF "orientation": stored sideways, show rotated 90 degrees
    image.save(tmp_path / "phone.jpg", exif=exif)
    photo, _ = load_photo(tmp_path / "phone.jpg")
    assert photo.size == (20, 40)


def run_review(scanned: list[ScannedCard], catalog_db: Path, answers: list[str]) -> tuple[Decisions, list[str]]:
    """Review with a fake user who types `answers` in turn. Returns the decisions and everything shown."""
    pending = list(answers)  # answers not typed yet
    shown: list[str] = []  # collects every line the review shows

    def ask(prompt: str) -> str:
        return pending.pop(0)  # the next typed answer

    def search(text: str) -> list[CardInfo]:
        return search_by_name(catalog_db, text)

    decisions = review_interactively(scanned, ask, shown.append, search)
    assert pending == [], "every answer should have been used"
    return decisions, shown


def test_interactive_review(scanned: list[ScannedCard], catalog_db: Path) -> None:
    best = [card.candidates[0].card.id for card in scanned]
    second = scanned[1].candidates[1].card.id
    decisions, _ = run_review(scanned, catalog_db, ["", "2", "s"])  # accept, pick 2nd guess, skip
    assert decisions == [best[0], second, None]


def test_interactive_search_by_name(scanned: list[ScannedCard], catalog_db: Path) -> None:
    decisions, shown = run_review(scanned, catalog_db, ["nothing like this", "golem", "1", "", ""])
    assert decisions[0] == "c3"  # Blue Golem, found by searching
    assert any("No card name contains 'nothing like this'" in line for line in shown)


def test_out_of_range_number_asks_again(scanned: list[ScannedCard], catalog_db: Path) -> None:
    decisions, _ = run_review(scanned, catalog_db, ["99", "", "", ""])  # "99" searches names, finds nothing
    assert None not in decisions


def test_automatic_review_skips_unsure_cards(scanned: list[ScannedCard]) -> None:
    scanned[0].confident = False  # pretend the first card was a poor match
    decisions = review_automatically(scanned)
    assert decisions[0] is None and None not in decisions[1:]


def test_automatic_review_skips_cards_with_several_printings(scanned: list[ScannedCard]) -> None:
    # Pretend the second card's picture is shared by two printings (like a normal and a Metal card).
    scanned[1].several_printings = True
    decisions = review_automatically(scanned)
    assert decisions[1] is None
    assert decisions[0] is not None
    assert decisions[2] is not None


def test_saving_keeps_photo_once_and_fills_collection(scanned: list[ScannedCard], tmp_path: Path, catalog_db: Path) -> None:
    con = db.connect(tmp_path / "collection.db")
    me = db.user_id(con, "me")
    decisions: Decisions = [card.candidates[0].card.id for card in scanned]
    for _ in range(2):  # the same photo scanned twice
        save_reviewed_scan(con, me, me, b"photo bytes", ".JPG", tmp_path / "scans", scanned, decisions, catalog_db)
    assert [p.suffix for p in (tmp_path / "scans").iterdir()] == [".jpg"]  # stored once, lower-case suffix
    assert db.collection(con, me, me) == {"c1": 2, "c2": 2, "c3": 2}
    assert con.execute("SELECT count(*) FROM scans").fetchone() == (2,)


def test_refused_save_leaves_no_photo(scanned: list[ScannedCard], tmp_path: Path, catalog_db: Path) -> None:
    con = db.connect(tmp_path / "collection.db")
    me = db.user_id(con, "me")
    alex = db.add_user(con, "alex")  # alex has no permission to change my collection
    decisions: Decisions = [card.candidates[0].card.id for card in scanned]
    with pytest.raises(PipelineError, match="permission to change"):
        save_reviewed_scan(con, alex, me, b"photo bytes", ".jpg", tmp_path / "scans", scanned, decisions, catalog_db)
    assert not (tmp_path / "scans").exists()


def test_search_treats_wildcards_literally(catalog_db: Path) -> None:
    assert search_by_name(catalog_db, "%") == []  # in LIKE, % alone would match every card
    assert search_by_name(catalog_db, "_") == []


def test_search_by_name(catalog_db: Path) -> None:
    assert [c.name for c in search_by_name(catalog_db, "GOLEM")] == ["Blue Golem"]
    found: list[CardInfo] = search_by_name(catalog_db, "e", limit=2)
    assert len(found) == 2
    assert sqlite3.connect(catalog_db).execute("SELECT count(*) FROM cards").fetchone() == (3,)


def test_draw_outlines_marks_every_card(scanned: list[ScannedCard]) -> None:
    photo = Image.new("RGB", (3200, 2400), (30, 110, 80))
    picture = draw_outlines(photo, scanned)
    assert max(picture.size) == 1600  # shrunk so it opens quickly
    assert picture is not photo  # the original photo is left untouched
    assert (np.asarray(photo) == (30, 110, 80)).all()  # no outline was drawn on the original
