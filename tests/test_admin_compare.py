"""admin/compare.py: installed vs candidate model on the same real photos, and installing."""

import json
from pathlib import Path

import pytest

from riftbound_card_db.admin import compare as compare_module
from riftbound_card_db.admin.compare import DIFFERENT_RUNS, NOTHING_MEASURED, Row, compare
from riftbound_card_db.errors import PipelineError
from riftbound_card_db.files import JsonObject, sha256_of
from riftbound_card_db.vision.evaluate_real import PhotoResult, models_used, save_real_results


def result(found: int, right: int, scans_right: int | None = None, expected: int = 10, scan_cards: int = 6) -> JsonObject:
    """An evaluate-real JSON as hand-written as possible: one photo of 10 cards, 8 labelled."""
    photo = {"photo": "a.jpg", "expected_cards": expected, "found_cards": found, "labelled": 8,
             "names_right": right, "wrong": [], "seconds": 1.0}
    scans = None if scans_right is None else {"cards": scan_cards, "right": scans_right, "skipped": 0}
    return {"models": {"head": "none", "detector": "classic"}, "photos": [photo], "scans": scans}


def write(job: Path, installed: JsonObject, candidate: JsonObject) -> Path:
    job.mkdir(parents=True, exist_ok=True)
    (job / "installed.json").write_text(json.dumps(installed), encoding="utf-8")
    (job / "candidate.json").write_text(json.dumps(candidate), encoding="utf-8")
    return job


def test_compare_no_loss(tmp_path: Path) -> None:
    c = compare(write(tmp_path / "job", result(9, 7, 4), result(9, 8, 5)))
    assert c is not None and c.no_loss
    assert c.rows == [Row("Cards found", 9, 10, 9, 10), Row("False finds", 0, 10, 0, 10, lower_is_better=True),
                      Row("Names right", 7, 8, 8, 8), Row("Held-out scans right", 4, 6, 5, 6)]
    assert c.problem is None


def test_compare_loss(tmp_path: Path) -> None:
    worse_names = compare(write(tmp_path / "a", result(9, 7), result(10, 6)))
    assert worse_names is not None and not worse_names.no_loss
    assert [row.name for row in worse_names.rows] == ["Cards found", "False finds", "Names right"]  # no scans: no row
    assert worse_names.worse() == ["Names right"]
    worse_scans = compare(write(tmp_path / "b", result(9, 7, 5), result(9, 7, 4)))
    assert worse_scans is not None and not worse_scans.no_loss


def test_finding_more_than_is_there_is_not_better(tmp_path: Path) -> None:
    """A false find (something that isn't a card) used to count as "found", so a detector that
    found more junk passed as no loss. Found is capped at the photo's cards; extras are false finds."""
    c = compare(write(tmp_path / "job", result(10, 7), result(12, 7)))
    assert c is not None
    assert c.rows[0] == Row("Cards found", 10, 10, 10, 10)
    assert c.rows[1] == Row("False finds", 0, 10, 2, 10, lower_is_better=True)
    assert not c.no_loss and c.worse() == ["False finds"]


def test_fewer_false_finds_is_no_loss(tmp_path: Path) -> None:
    c = compare(write(tmp_path / "job", result(11, 7), result(10, 7)))
    assert c is not None and c.no_loss and c.rows[1] == Row("False finds", 1, 10, 0, 10, lower_is_better=True)


def test_compare_needs_both_results(tmp_path: Path) -> None:
    job = write(tmp_path / "job", result(9, 7), result(9, 7))
    (job / "candidate.json").unlink()
    assert compare(job) is None
    assert compare(tmp_path / "missing") is None


def test_runs_of_different_photos_or_scans_are_not_compared(tmp_path: Path) -> None:
    """A loss can hide behind different totals (a scan confirmed between the two runs, say)."""
    for name, installed, candidate in [
        ("expected", result(9, 7), result(10, 8, expected=12)),
        ("scan cards", result(9, 7, 4), result(9, 7, 5, scan_cards=7)),
        ("scans in one run only", result(9, 7), result(9, 7, 5)),
    ]:
        c = compare(write(tmp_path / name, installed, candidate))
        assert c is not None and c.problem == DIFFERENT_RUNS and not c.no_loss, name


def test_damaged_results_are_a_pipeline_error(tmp_path: Path) -> None:
    broken = result(9, 7)
    broken["photos"] = [{"photo": "a.jpg"}]  # fields missing
    with pytest.raises(PipelineError, match="not an evaluate-real result"):
        compare(write(tmp_path / "job", result(9, 7), broken))
    (tmp_path / "job" / "candidate.json").write_text("[1, 2", encoding="utf-8")
    with pytest.raises(PipelineError):
        compare(tmp_path / "job")


def test_compare_reads_what_save_real_results_writes(tmp_path: Path) -> None:
    """The real writers (models_used, save_real_results), not a hand-written dict: the models
    keys are what the install gate checks, so renaming one breaks this test."""
    head, weights = tmp_path / "h.npy", tmp_path / "best.pt"
    head.write_bytes(b"head")
    weights.write_bytes(b"weights")
    photo = PhotoResult(photo="a.jpg", expected_cards=10, found_cards=9, labelled=8, names_right=7, wrong=[], seconds=1.0)
    save_real_results([photo], None, models_used(tmp_path / "missing.npy", None), tmp_path / "installed.json")
    save_real_results([photo], None, models_used(head, weights), tmp_path / "candidate.json")
    c = compare(tmp_path)
    assert c is not None and c.no_loss
    assert c.installed["models"] == {"head": "none", "detector": "classic"}
    assert c.candidate["models"][compare_module.SHA_KEY["identifier"]] == sha256_of(head)
    assert c.candidate["models"][compare_module.SHA_KEY["detector"]] == sha256_of(weights)


def test_installers_copy_to_the_models_in_use(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    head, detector = tmp_path / "models" / "identify_head.npy", tmp_path / "models" / "card_detector.pt"
    monkeypatch.setattr(compare_module, "HEAD_PATH", head)  # never touch the real models in a test
    monkeypatch.setattr(compare_module, "DETECTOR_PATH", detector)
    (tmp_path / "new.npy").write_bytes(b"head")
    (tmp_path / "best.pt").write_bytes(b"weights")
    assert compare_module.install_head(tmp_path / "new.npy") == head and head.read_bytes() == b"head"
    assert compare_module.install_detector(tmp_path / "best.pt") == detector and detector.read_bytes() == b"weights"


def test_install_file_swaps_in_only_the_measured_bytes(tmp_path: Path) -> None:
    destination = tmp_path / "models" / "identify_head.npy"
    destination.parent.mkdir()
    destination.write_bytes(b"old")
    new = tmp_path / "new.npy"
    new.write_bytes(b"retrained")
    with pytest.raises(PipelineError, match="changed since"):
        compare_module.install_file(new, destination, expected_sha256=sha256_of(tmp_path / "models" / "identify_head.npy"))
    assert destination.read_bytes() == b"old" and [f.name for f in destination.parent.iterdir()] == ["identify_head.npy"]
    assert compare_module.install_file(new, destination, sha256_of(new)) == destination
    assert destination.read_bytes() == b"retrained" and [f.name for f in destination.parent.iterdir()] == ["identify_head.npy"]


def test_nothing_measured_is_not_a_pass(tmp_path: Path) -> None:
    """No labelled photos and no scans: every row is 0/0, which proves nothing."""
    empty: JsonObject = {"models": {"head": "none", "detector": "classic"}, "photos": [], "scans": None}
    c = compare(write(tmp_path / "job", empty, empty))
    assert c is not None and c.problem == NOTHING_MEASURED and not c.no_loss
    assert "data/real_photos/" in NOTHING_MEASURED
