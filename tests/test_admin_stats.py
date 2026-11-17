"""The admin page's numbers: scan statistics and the small file readers."""

import json
from pathlib import Path

import pytest

from riftbound_card_db.admin.stats import data_status, detector_curve, latest_json, scan_stats
from riftbound_card_db.collection.db import ScanOutcome
from riftbound_card_db.paths import DataPaths


def test_scan_stats() -> None:
    outcomes = [ScanOutcome(1, "2026-11-16T10:00:00+00:00", "a", "a"),
                ScanOutcome(1, "2026-11-16T10:00:00+00:00", "a", "b"),
                ScanOutcome(2, "2026-11-17T10:00:00+00:00", "c", None)]
    s = scan_stats(outcomes)
    assert s is not None and s.cards == 3 and s.first_guess_kept == 0.5 and s.skipped == pytest.approx(1 / 3)
    assert s.scans == 2
    assert s.by_week == [("2026-W47", 3, 0.5)]


def test_scans_counted_by_id_not_time() -> None:
    same_time = "2026-11-16T10:00:00+00:00"
    s = scan_stats([ScanOutcome(1, same_time, "a", "a"), ScanOutcome(2, same_time, "b", "b")])
    assert s is not None and s.scans == 2


def test_scan_stats_weeks_oldest_first() -> None:
    s = scan_stats([ScanOutcome(1, "2026-11-24T10:00:00+00:00", "a", "a"), ScanOutcome(1, "2026-11-16T10:00:00+00:00", "a", "b")])
    assert s is not None and [w for w, _, _ in s.by_week] == ["2026-W47", "2026-W48"]


def test_scan_stats_empty() -> None:
    assert scan_stats([]) is None


def test_latest_json_picks_newest(tmp_path: Path) -> None:
    (tmp_path / "20261101T000000Z-seed0.json").write_text(json.dumps({"n": 1}))
    (tmp_path / "20261102T000000Z-seed0.json").write_text(json.dumps({"n": 2}))
    found = latest_json(tmp_path, "*.json")
    assert found is not None and found[0].name.startswith("20261102") and found[1]["n"] == 2


def test_latest_json_nothing(tmp_path: Path) -> None:
    assert latest_json(tmp_path / "missing", "*.json") is None
    assert latest_json(tmp_path, "*.json") is None


def test_detector_curve(tmp_path: Path) -> None:
    csv_file = tmp_path / "results.csv"
    csv_file.write_text("                  epoch,    train/box_loss,  metrics/mAP50-95(B)\n"
                        "                      1,             1.5,             0.25\n"
                        "                      2,             1.2,             0.5\n")
    assert detector_curve(csv_file) == [(1, 0.25), (2, 0.5)]
    assert detector_curve(tmp_path / "nope.csv") is None


def test_data_status_without_catalog(tmp_path: Path) -> None:
    assert data_status(DataPaths(tmp_path)) is None
