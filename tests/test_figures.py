"""The admin figures: drawn from saved results, skipped (with a reason) when there are none."""

import json
import os
from pathlib import Path
from typing import Any

from riftbound_card_db.admin import jobs
from riftbound_card_db.admin.figures import FIGURES, accuracy_over_time, make_figures, new_vs_in_use, read_colours
from riftbound_card_db.paths import DataPaths

PNG = b"\x89PNG\r\n\x1a\n"


def close(fig: Any) -> None:
    import matplotlib.pyplot

    matplotlib.pyplot.close(fig)


def write_simulated(paths: DataPaths, stamp: str, top1: float) -> None:
    paths.benchmarks.mkdir(parents=True, exist_ok=True)
    single = {"seed": 0, "samples": 300, "top1": top1, "top3": 1.0, "same_name_top1": 0.99}
    (paths.benchmarks / f"{stamp}-seed0.json").write_text(json.dumps({"single_cards": single, "photos": []}))


def write_real(paths: DataPaths, stamp: str, right: int, head_sha: str = "h1", scans: dict[str, int] | None = None) -> None:
    paths.benchmarks_real.mkdir(parents=True, exist_ok=True)
    photo = {"photo": "a.jpg", "expected_cards": 9, "found_cards": 9, "labelled": 9, "names_right": right,
             "wrong": [], "seconds": 1.0}
    models = {"head": "identify_head.npy", "head_sha256": head_sha, "detector": "card_detector.pt", "detector_sha256": "d1"}
    (paths.benchmarks_real / f"{stamp}.json").write_text(json.dumps({"models": models, "photos": [photo], "scans": scans}))


def training_job(paths: DataPaths, job_id: str, running: bool) -> Path:
    """A train-identifier job folder; running = this process "is" its runner (job_state says running)."""
    folder = paths.admin_jobs / job_id
    folder.mkdir(parents=True)
    jobs.write_job(folder, jobs.Job(job_id, "train-identifier", "me", "2026-11-17T09:00:00+00:00",
                                    os.getpid() if running else None, None if running else "2026-11-17T09:10:00+00:00",
                                    None if running else 0, 1))
    return folder


def write_comparison(folder: Path, installed_right: int, candidate_right: int) -> None:
    for name, right in (("installed.json", installed_right), ("candidate.json", candidate_right)):
        photo = {"photo": "a.jpg", "expected_cards": 10, "found_cards": 9, "labelled": 8, "names_right": right,
                 "wrong": [], "seconds": 1.0}
        (folder / name).write_text(json.dumps({"models": {}, "photos": [photo], "scans": None}))


def texts(fig: Any) -> str:
    """Every piece of text drawn in the figure (titles, labels, annotations), for asserting on."""
    return " ".join(t.get_text() for t in fig.findobj(lambda o: hasattr(o, "get_text")))


def test_there_are_two_figures() -> None:
    assert list(FIGURES) == ["accuracy-over-time.png", "new-vs-in-use.png"]


def test_nothing_run_yet_skips_both(tmp_path: Path) -> None:
    result = make_figures(DataPaths(tmp_path / "data"))
    assert "no evaluation run yet" in (result["accuracy-over-time.png"] or "")
    assert "no training job yet" in (result["new-vs-in-use.png"] or "")


def test_accuracy_over_time_shows_counts_scans_and_model_changes(tmp_path: Path) -> None:
    paths = DataPaths(tmp_path / "data")
    write_simulated(paths, "20261101T000000Z", 0.95)
    write_real(paths, "20261101T010000Z", 8)
    write_real(paths, "20261105T010000Z", 9, head_sha="h2", scans={"cards": 4, "right": 3, "skipped": 0})
    fig = accuracy_over_time(paths, read_colours())
    drawn = texts(fig)
    close(fig)
    assert "8/9" in drawn and "9/9" in drawn  # the counts, so a small test set shows
    assert "models changed" in drawn  # h1 -> h2
    assert "held-out scans" in drawn and "simulated photos" in drawn
    assert make_figures(paths)["accuracy-over-time.png"] is None
    assert (paths.figures / "accuracy-over-time.png").read_bytes().startswith(PNG)


def test_same_models_mark_no_change(tmp_path: Path) -> None:
    paths = DataPaths(tmp_path / "data")
    write_real(paths, "20261101T010000Z", 8)
    write_real(paths, "20261105T010000Z", 9)
    fig = accuracy_over_time(paths, read_colours())
    assert "models changed" not in texts(fig)
    close(fig)


def test_figures_are_reproducible(tmp_path: Path) -> None:
    paths = DataPaths(tmp_path / "data")
    write_simulated(paths, "20261101T000000Z", 0.95)
    write_real(paths, "20261101T010000Z", 8)
    write_comparison(training_job(paths, "20261117T090000Z", running=False), 7, 8)
    make_figures(paths)
    first = {n: (paths.figures / n).read_bytes() for n in FIGURES}
    make_figures(paths)
    assert first == {n: (paths.figures / n).read_bytes() for n in FIGURES}


def test_damaged_input_skips_only_its_own_figure(tmp_path: Path) -> None:
    paths = DataPaths(tmp_path / "data")
    paths.benchmarks_real.mkdir(parents=True)
    (paths.benchmarks_real / "20261101T010000Z.json").write_text("{not json")
    write_comparison(training_job(paths, "20261117T090000Z", running=False), 7, 8)
    result = make_figures(paths)
    assert "damaged" in (result["accuracy-over-time.png"] or "")
    assert result["new-vs-in-use.png"] is None
    saved = json.loads((paths.figures / "skipped.json").read_text())
    assert set(saved) == {"accuracy-over-time.png"}


def test_badly_named_result_file_is_a_reason(tmp_path: Path) -> None:
    paths = DataPaths(tmp_path / "data")
    paths.benchmarks_real.mkdir(parents=True)
    (paths.benchmarks_real / "mine.json").write_text("{}")
    assert "isn't named like a saved result" in (make_figures(paths)["accuracy-over-time.png"] or "")


def test_damaged_comparison_skips_its_figure(tmp_path: Path) -> None:
    paths = DataPaths(tmp_path / "data")
    folder = training_job(paths, "20261117T090000Z", running=False)
    (folder / "installed.json").write_text("{bad")
    (folder / "candidate.json").write_text("{bad")
    assert "damaged" in (make_figures(paths)["new-vs-in-use.png"] or "")


def test_new_vs_in_use_shows_job_counts_difference_and_verdict(tmp_path: Path) -> None:
    paths = DataPaths(tmp_path / "data")
    write_comparison(training_job(paths, "20261117T090000Z", running=False), 7, 8)
    fig = new_vs_in_use(paths, read_colours())
    drawn = texts(fig)
    close(fig)
    assert "20261117T090000Z" in drawn
    assert "7/8" in drawn and "8/8" in drawn and "(+1)" in drawn
    assert "can be installed" in drawn


def test_worse_model_says_not_installable(tmp_path: Path) -> None:
    paths = DataPaths(tmp_path / "data")
    write_comparison(training_job(paths, "20261117T090000Z", running=False), 8, 6)
    fig = new_vs_in_use(paths, read_colours())
    drawn = texts(fig)
    close(fig)
    assert "Worse on names right: not installable" in drawn and "(-2)" in drawn


def test_new_vs_in_use_inside_its_own_training_job(tmp_path: Path) -> None:
    """The figures step runs while its training job is still "running": that job's comparison is
    drawn, never an older job's; with no comparison yet, the figure says it is still training."""
    paths = DataPaths(tmp_path / "data")
    write_comparison(training_job(paths, "20261116T090000Z", running=False), 7, 8)  # an older, finished job
    current = training_job(paths, "20261117T090000Z", running=True)
    assert make_figures(paths)["new-vs-in-use.png"] == "job 20261117T090000Z is still training"
    write_comparison(current, 6, 6)  # both evaluations ran; the figures step comes next
    fig = new_vs_in_use(paths, read_colours())
    assert "20261117T090000Z" in texts(fig)
    close(fig)


def test_old_figure_files_are_removed(tmp_path: Path) -> None:
    paths = DataPaths(tmp_path / "data")
    paths.figures.mkdir(parents=True)
    (paths.figures / "scans-by-week.png").write_bytes(PNG)  # from the six figures this replaced
    make_figures(paths)
    assert not (paths.figures / "scans-by-week.png").exists()


def test_false_finds_row_says_fewer_is_better(tmp_path: Path) -> None:
    paths = DataPaths(tmp_path / "data")
    folder = training_job(paths, "20261117T090000Z", running=False)
    for name, found in (("installed.json", 11), ("candidate.json", 12)):  # 10 cards in the photo
        photo = {"photo": "a.jpg", "expected_cards": 10, "found_cards": found, "labelled": 8, "names_right": 8,
                 "wrong": [], "seconds": 1.0}
        (folder / name).write_text(json.dumps({"models": {}, "photos": [photo], "scans": None}))
    fig = new_vs_in_use(paths, read_colours())
    drawn = texts(fig)
    close(fig)
    assert "False finds (fewer is better)  (+1)" in drawn
    assert "Worse on false finds: not installable" in drawn
