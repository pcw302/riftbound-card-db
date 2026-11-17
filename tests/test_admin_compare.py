"""admin/compare.py: installed vs candidate model on the same real photos, and installing."""

import json
from pathlib import Path

import pytest

from riftbound_card_db.admin import compare as compare_module
from riftbound_card_db.admin.compare import compare
from riftbound_card_db.files import JsonObject
from riftbound_card_db.vision.evaluate_real import PhotoResult, save_real_results


def result(found: int, right: int, scans_right: int | None = None) -> JsonObject:
    """An evaluate-real JSON as hand-written as possible: one photo of 10 cards, 8 labelled."""
    photo = {"photo": "a.jpg", "expected_cards": 10, "found_cards": found, "labelled": 8,
             "names_right": right, "wrong": [], "seconds": 1.0}
    scans = None if scans_right is None else {"cards": 6, "right": scans_right, "skipped": 0}
    return {"models": {"head": "none", "detector": "classic"}, "photos": [photo], "scans": scans}


def write(job: Path, installed: JsonObject, candidate: JsonObject) -> Path:
    job.mkdir(parents=True, exist_ok=True)
    (job / "installed.json").write_text(json.dumps(installed), encoding="utf-8")
    (job / "candidate.json").write_text(json.dumps(candidate), encoding="utf-8")
    return job


def test_compare_no_loss(tmp_path: Path) -> None:
    c = compare(write(tmp_path / "job", result(9, 7, 4), result(9, 8, 5)))
    assert c is not None and c.no_loss
    assert c.rows == [("Cards found", "9/10", "9/10"), ("Names right", "7/8", "8/8"),
                      ("Held-out scans right", "4/6", "5/6")]


def test_compare_loss(tmp_path: Path) -> None:
    worse_names = compare(write(tmp_path / "a", result(9, 7), result(10, 6)))
    assert worse_names is not None and not worse_names.no_loss
    assert [row[0] for row in worse_names.rows] == ["Cards found", "Names right"]  # no scans measured: no row
    worse_scans = compare(write(tmp_path / "b", result(9, 7, 5), result(9, 7, 4)))
    assert worse_scans is not None and not worse_scans.no_loss


def test_compare_needs_both_results(tmp_path: Path) -> None:
    job = write(tmp_path / "job", result(9, 7), result(9, 7))
    (job / "candidate.json").unlink()
    assert compare(job) is None
    assert compare(tmp_path / "missing") is None


def test_compare_reads_what_save_real_results_writes(tmp_path: Path) -> None:
    """The real writer, not a hand-written dict: the models key is what the install gate checks."""
    photo = PhotoResult(photo="a.jpg", expected_cards=10, found_cards=9, labelled=8, names_right=7, wrong=[], seconds=1.0)
    save_real_results([photo], None, {"head": "none", "detector": "classic"}, tmp_path / "installed.json")
    save_real_results([photo], None, {"head": "/x/h.npy", "head_sha256": "abc", "detector": "classic"},
                      tmp_path / "candidate.json")
    c = compare(tmp_path)
    assert c is not None and c.no_loss and c.candidate["models"]["head_sha256"] == "abc"


def test_installers_copy_to_the_models_in_use(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    head, detector = tmp_path / "models" / "identify_head.npy", tmp_path / "models" / "card_detector.pt"
    monkeypatch.setattr(compare_module, "HEAD_PATH", head)  # never touch the real models in a test
    monkeypatch.setattr(compare_module, "DETECTOR_PATH", detector)
    (tmp_path / "new.npy").write_bytes(b"head")
    (tmp_path / "best.pt").write_bytes(b"weights")
    assert compare_module.install_head(tmp_path / "new.npy") == head and head.read_bytes() == b"head"
    assert compare_module.install_detector(tmp_path / "best.pt") == detector and detector.read_bytes() == b"weights"
