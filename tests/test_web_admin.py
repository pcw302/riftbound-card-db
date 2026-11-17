"""The /admin page: admins only, and it renders before anything has been run."""

import json
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from riftbound_card_db.collection import db
from riftbound_card_db.paths import DataPaths
from riftbound_card_db.vision.evaluate_real import PhotoResult, save_real_results
from riftbound_card_db.web.app import create_app
from riftbound_card_db.web.config import no_login_config
from web_helpers import FakeGoogle, make_config, sign_in


@pytest.fixture
def con(tmp_path: Path) -> sqlite3.Connection:
    return db.connect(tmp_path / "collection.db")


@pytest.fixture
def alex(tmp_path: Path, google: FakeGoogle, con: sqlite3.Connection) -> TestClient:
    client = TestClient(create_app(make_config(tmp_path), login=google))
    sign_in(client)
    return client


def test_non_admin_gets_404(alex: TestClient) -> None:
    r = alex.get("/admin")
    assert r.status_code == 404 and "There is no page here." in r.text


def test_admin_sees_page_and_nav(alex: TestClient, con: sqlite3.Connection) -> None:
    db.set_admin(con, "alex", True)
    r = alex.get("/admin")
    assert r.status_code == 200 and 'href="/admin"' in r.text


def test_nav_hides_admin_from_others(alex: TestClient) -> None:
    assert 'href="/admin"' not in alex.get("/collection").text


def test_admin_page_with_no_data(alex: TestClient, con: sqlite3.Connection) -> None:
    db.set_admin(con, "alex", True)
    r = alex.get("/admin")
    assert r.status_code == 200 and r.text.count("Not run yet") >= 3


def test_admin_page_shows_scan_statistics(alex: TestClient, con: sqlite3.Connection) -> None:
    db.set_admin(con, "alex", True)
    uid = db.user_id(con, "alex")
    with con:
        con.execute("INSERT INTO scans (id, user_id, photo_file, scanned_at, scanned_by) VALUES (1, ?, 'p', '2026-11-16T10:00:00+00:00', ?)", (uid, uid))
        con.execute("INSERT INTO scan_cards (scan_id, position, corners, predicted_id, predicted_score, chosen_id) VALUES (1, 1, '[]', 'c1', 0.9, 'c1')")
        con.execute("INSERT INTO scan_cards (scan_id, position, corners, predicted_id, predicted_score, chosen_id) VALUES (1, 2, '[]', 'c2', 0.9, NULL)")
    r = alex.get("/admin")
    assert "2026-W47" in r.text and "first guess kept" in r.text


def test_no_login_admin(tmp_path: Path) -> None:
    con = db.connect(tmp_path / "collection.db")
    client = TestClient(create_app(no_login_config("me", tmp_path)))
    assert client.get("/admin").status_code == 404
    db.set_admin(con, "me", True)
    assert client.get("/admin").status_code == 200


def test_admin_page_shows_every_results_section(alex: TestClient, con: sqlite3.Connection, tmp_path: Path) -> None:
    db.set_admin(con, "alex", True)
    paths = DataPaths(tmp_path)
    paths.benchmarks.mkdir(parents=True)
    (paths.benchmarks / "20261116T100000Z-seed0.json").write_text(json.dumps({
        "single_cards": {"seed": 0, "samples": 300, "top1": 0.9876, "top3": 1.0, "same_name_top1": 0.997},
        "photos": [{"detector": "ai", "seed": 0, "photos": 40, "cards": 200, "detection_recall": 0.9512,
                    "recall_touching": 0.9, "false_detections": 7, "end_to_end_top1": 0.9, "seconds_per_photo": 1.25}],
    }), encoding="utf-8")
    (paths.identifier_runs / "seed0").mkdir(parents=True)
    (paths.identifier_runs / "seed0" / "report.json").write_text(json.dumps({
        "held_out_cards": 111, "trained_cards": 888, "trained_cards_before": 0.5, "trained_cards_after": 0.6,
        "held_out_before": 0.4, "held_out_after": 0.5, "held_out_tough_before": 0.3, "held_out_tough_after": 0.4,
    }), encoding="utf-8")
    (paths.detector_runs / "card_detector").mkdir(parents=True)
    (paths.detector_runs / "card_detector" / "results.csv").write_text(
        "epoch, metrics/mAP50-95(B)\n1, 0.5\n2, 0.8123\n", encoding="utf-8")
    result = PhotoResult(photo="a.jpg", expected_cards=10, found_cards=9, labelled=8, names_right=7, wrong=["Lux"], seconds=1.0)
    save_real_results([result], {"cards": 6, "right": 5, "skipped": 1}, {"head": "/m/my_head.npy", "detector": "classic"},
                      paths.benchmarks_real / "20261117T083000Z.json")

    r = alex.get("/admin")
    assert r.status_code == 200
    assert "98.8%" in r.text  # simulated top-1
    assert "60.0%" in r.text  # identifier, trained cards after
    assert "0.812" in r.text  # detector training
    assert "9/10" in r.text and "7/8 (87.5%)" in r.text  # real photos: found / expected, right / labelled
    assert "2026-11-17" in r.text and "my_head.npy" in r.text and "classic" in r.text
    assert "Held-out scans" in r.text and "5/6" in r.text
