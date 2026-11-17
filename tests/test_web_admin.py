"""The /admin page: admins only, and it renders before anything has been run."""

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from riftbound_card_db.collection import db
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
