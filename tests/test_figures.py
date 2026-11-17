"""The admin figures: drawn from saved results, skipped (with a reason) when there are none."""

import json
import sqlite3
from pathlib import Path

import pytest

from riftbound_card_db.admin.figures import FIGURES, make_figures
from riftbound_card_db.collection import db
from riftbound_card_db.paths import DataPaths

PNG = b"\x89PNG\r\n\x1a\n"


@pytest.fixture
def con(tmp_path: Path) -> sqlite3.Connection:
    return db.connect(tmp_path / "collection.db")


def write_benchmark(paths: DataPaths, stamp: str, top1: float) -> None:
    paths.benchmarks.mkdir(parents=True, exist_ok=True)
    single = {"seed": 0, "samples": 300, "top1": top1, "top3": 1.0, "same_name_top1": 0.99, "seconds_per_card": 0.1,
              "confirm_below": 0.5, "correct_flagged": 0.05, "wrong_flagged": 0.9, "wrong_name_flagged": 0.9,
              "threshold_table": [[0.3, 0.0, 0.4], [0.5, 0.05, 0.9], [0.7, 0.3, 1.0]], "misses": []}
    (paths.benchmarks / f"{stamp}-seed0.json").write_text(json.dumps({"single_cards": single, "photos": []}))


def add_scans(con: sqlite3.Connection) -> None:
    uid = db.user_id(con, "me")
    with con:
        for i, day in enumerate(("2026-11-09", "2026-11-16"), start=1):
            con.execute("INSERT INTO scans (id, user_id, photo_file, scanned_at, scanned_by) VALUES (?, ?, 'p', ?, ?)",
                        (i, uid, f"{day}T10:00:00+00:00", uid))
            con.execute("INSERT INTO scan_cards (scan_id, position, corners, predicted_id, predicted_score, chosen_id) VALUES (?, 1, '[]', 'a', 0.9, 'a')", (i,))


def test_figures_from_fixtures(tmp_path: Path, con: sqlite3.Connection) -> None:
    paths = DataPaths(tmp_path / "data")
    write_benchmark(paths, "20261101T000000Z", 0.95)
    write_benchmark(paths, "20261102T000000Z", 0.97)
    (paths.identifier_runs / "seed0").mkdir(parents=True)
    (paths.identifier_runs / "seed0" / "report.json").write_text(json.dumps({
        "trained_cards_before": 0.9, "trained_cards_after": 0.99, "held_out_before": 0.8, "held_out_after": 0.9,
        "held_out_tough_before": 0.5, "held_out_tough_after": 0.7}))
    add_scans(con)
    result = make_figures(paths, con)
    assert list(result) == list(FIGURES)
    for name in ("benchmark-history.png", "confirm-threshold.png", "scans-by-week.png", "identifier-before-after.png"):
        assert result[name] is None
        assert (paths.figures / name).read_bytes().startswith(PNG)
    assert result["detector-training.png"] and "train-detector" in result["detector-training.png"]
    assert result["candidate-vs-installed.png"] and "training job" in result["candidate-vs-installed.png"]
    assert not (paths.figures / "detector-training.png").exists()
    assert not list(paths.figures.glob("*.tmp"))


def test_nothing_run_yet_skips_everything(tmp_path: Path, con: sqlite3.Connection) -> None:
    result = make_figures(DataPaths(tmp_path / "data"), con)
    assert all(reason for reason in result.values()) and "no benchmark run yet" == result["benchmark-history.png"]


def test_detector_curve_figure(tmp_path: Path, con: sqlite3.Connection) -> None:
    paths = DataPaths(tmp_path / "data")
    run = paths.detector_runs / "card_detector"
    run.mkdir(parents=True)
    (run / "results.csv").write_text("epoch, metrics/mAP50-95(B)\n1, 0.2\n2, 0.4\n")
    assert make_figures(paths, con)["detector-training.png"] is None


def test_figures_are_reproducible(tmp_path: Path, con: sqlite3.Connection) -> None:
    paths = DataPaths(tmp_path / "data")
    write_benchmark(paths, "20261101T000000Z", 0.95)
    add_scans(con)
    make_figures(paths, con)
    first = {n: (paths.figures / n).read_bytes() for n in ("benchmark-history.png", "scans-by-week.png")}
    make_figures(paths, con)
    assert first == {n: (paths.figures / n).read_bytes() for n in first}


def test_damaged_inputs_skip_only_their_own_figure(tmp_path: Path, con: sqlite3.Connection) -> None:
    paths = DataPaths(tmp_path / "data")
    write_benchmark(paths, "20261101T000000Z", 0.95)
    write_benchmark(paths, "20261101T093000Z", 0.96)  # same day as the first: still told apart
    (paths.benchmarks / "20261103T000000Z-seed0.json").write_text(json.dumps(
        {"single_cards": {"top1": 1, "threshold_table": [[0.5]], "confirm_below": 0.5}, "photos": []}))
    add_scans(con)
    (paths.detector_runs / "card_detector").mkdir(parents=True)
    (paths.detector_runs / "card_detector" / "results.csv").write_text("epoch, wrong\n1, x\n")
    (paths.identifier_runs / "seed0").mkdir(parents=True)
    (paths.identifier_runs / "seed0" / "report.json").write_text("{not json")
    result = make_figures(paths, con)
    assert result["scans-by-week.png"] is None
    for name in ("confirm-threshold.png", "detector-training.png", "identifier-before-after.png"):
        assert "damaged" in (result[name] or ""), name
    assert result["benchmark-history.png"] and "damaged" in result["benchmark-history.png"]  # top3 missing in the bad file
    saved = json.loads((paths.figures / "skipped.json").read_text())
    assert set(saved) == {n for n, r in result.items() if r} and not (paths.figures / "confirm-threshold.png").exists()


def test_damaged_comparison_skips_its_figure(tmp_path: Path, con: sqlite3.Connection) -> None:
    from riftbound_card_db.admin import jobs

    paths = DataPaths(tmp_path / "data")
    folder = paths.admin_jobs / "20261117T090000Z"
    folder.mkdir(parents=True)
    jobs.write_job(folder, jobs.Job("20261117T090000Z", "train-identifier", "me", "2026-11-17T09:00:00+00:00", None,
                                    "2026-11-17T09:10:00+00:00", 0, 1))
    (folder / "installed.json").write_text("{bad")
    (folder / "candidate.json").write_text("{bad")
    add_scans(con)
    result = make_figures(paths, con)
    assert result["candidate-vs-installed.png"] and "damaged" in result["candidate-vs-installed.png"]
    assert result["scans-by-week.png"] is None


def test_run_labels_tell_same_day_runs_apart() -> None:
    from riftbound_card_db.admin.figures import run_label

    assert run_label("20261101T000000Z-seed0.json") != run_label("20261101T093000Z-seed0.json")
    assert run_label("20261101T093000Z-seed2.json") == "11-01 09:30 s2"


def training_job(paths: DataPaths, job_id: str, running: bool) -> Path:
    """A train-identifier job folder; running = this process "is" its runner (job_state says running)."""
    import os

    from riftbound_card_db.admin import jobs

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


def test_candidate_figure_is_drawn_with_its_job_id(tmp_path: Path, con: sqlite3.Connection) -> None:
    from riftbound_card_db.admin.figures import candidate_vs_installed, read_colours

    paths = DataPaths(tmp_path / "data")
    write_comparison(training_job(paths, "20261117T090000Z", running=False), 7, 8)
    assert make_figures(paths, con)["candidate-vs-installed.png"] is None
    assert (paths.figures / "candidate-vs-installed.png").read_bytes().startswith(PNG)
    fig = candidate_vs_installed(paths, con, read_colours())
    assert "20261117T090000Z" in fig.axes[0].get_title(loc="left")
    import matplotlib.pyplot

    matplotlib.pyplot.close(fig)


def test_candidate_figure_inside_its_own_training_job(tmp_path: Path, con: sqlite3.Connection) -> None:
    """The figures step runs while its training job is still "running": that job's comparison is
    drawn, never an older job's; with no comparison yet, the figure says it is still training."""
    from riftbound_card_db.admin.figures import candidate_vs_installed, read_colours

    paths = DataPaths(tmp_path / "data")
    write_comparison(training_job(paths, "20261116T090000Z", running=False), 7, 8)  # an older, finished job
    current = training_job(paths, "20261117T090000Z", running=True)
    assert make_figures(paths, con)["candidate-vs-installed.png"] == "job 20261117T090000Z is still training"
    write_comparison(current, 6, 6)  # both evaluations ran; the figures step comes next
    fig = candidate_vs_installed(paths, con, read_colours())
    assert "20261117T090000Z" in fig.axes[0].get_title(loc="left")
    import matplotlib.pyplot

    matplotlib.pyplot.close(fig)
