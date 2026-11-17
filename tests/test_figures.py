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
