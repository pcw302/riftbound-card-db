"""The admin Users page (/admin/users): users with their counts, and kept uploads."""

import io
import json
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from riftbound_card_db.admin import uploads
from riftbound_card_db.collection import db
from riftbound_card_db.errors import NotFound
from riftbound_card_db.web.app import create_app
from riftbound_card_db.web.uploads import keep_upload
from web_helpers import FakeGoogle, make_config, sign_in


@pytest.fixture
def con(tmp_path: Path) -> sqlite3.Connection:
    return db.connect(tmp_path / "collection.db")


@pytest.fixture
def alex(tmp_path: Path, google: FakeGoogle, con: sqlite3.Connection) -> TestClient:
    client = TestClient(create_app(make_config(tmp_path), login=google))
    sign_in(client)  # alex, not an admin yet
    return client


def jpeg(colour: tuple[int, int, int] = (200, 40, 40), size: tuple[int, int] = (1200, 900)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, colour).save(buffer, "JPEG")
    return buffer.getvalue()


def test_only_admins_see_it(alex: TestClient, con: sqlite3.Connection, tmp_path: Path) -> None:
    folder = keep_upload(tmp_path / "uploads", 1, jpeg(), ".jpg", None, "No card was detected in the photo.")
    for address in ["/admin/users", f"/admin/uploads/{folder.name}/photo", f"/admin/uploads/{folder.name}/thumb.jpg"]:
        assert alex.get(address).status_code == 404, address  # the same answer as a missing page
    db.set_admin(con, "alex", True)
    assert alex.get("/admin/users").status_code == 200
    assert 'href="/admin/users"' in alex.get("/admin").text


def test_users_and_their_uploads(alex: TestClient, con: sqlite3.Connection, tmp_path: Path) -> None:
    db.set_admin(con, "alex", True)
    alex_id = db.user_id(con, "alex")
    sam = db.add_user(con, "sam")
    failed = keep_upload(tmp_path / "uploads", sam, jpeg((10, 10, 10)), ".jpg", None, "No card was detected in the photo.")
    photo = jpeg()
    found = keep_upload(tmp_path / "uploads", alex_id, photo, ".jpg", [])
    # alex saved that photo as a scan (scans store the photo as <sha256>.jpg)
    sha = json.loads((found / "upload.json").read_text())["photo_sha256"]
    with con:
        con.execute("INSERT INTO scans (user_id, photo_file, scanned_at, scanned_by) VALUES (?, ?, ?, ?)",
                    (alex_id, f"{sha}.jpg", "2026-12-01T10:00:00+00:00", alex_id))

    text = alex.get("/admin/users").text
    assert "Users (3)" in text and "alex@example.com" in text.lower()  # alex, sam and the default `me`
    assert "Uploads (2)" in text and "1 with an error" in text
    assert "No card was detected in the photo." in text and "0 cards found" in text
    assert text.count('class="badge ok">saved') == 1
    assert f'/admin/users?uploader={sam}#uploads' in text

    only_sam = alex.get(f"/admin/users?uploader={sam}").text
    assert "Uploads by sam (1)" in only_sam and failed.name in only_sam and found.name not in only_sam

    assert alex.get(f"/admin/uploads/{found.name}/photo").content == photo
    thumb = alex.get(f"/admin/uploads/{found.name}/thumb.jpg")
    assert thumb.headers["content-type"] == "image/jpeg"
    assert max(Image.open(io.BytesIO(thumb.content)).size) <= max(uploads.THUMB_SIZE)
    assert (tmp_path / "upload_thumbs" / f"{found.name}.jpg").is_file()  # made once, outside the upload folder
    assert sorted(p.name for p in found.iterdir()) == ["photo.jpg", "upload.json"]


def test_bad_folder_names_are_refused(alex: TestClient, con: sqlite3.Connection, tmp_path: Path) -> None:
    db.set_admin(con, "alex", True)
    (tmp_path / "secret.txt").write_text("not a photo")
    for folder in ["..", "..%2F..", "20261201T000000000000Z-zzzzzzzzzzzz", "x"]:
        assert alex.get(f"/admin/uploads/{folder}/photo").status_code == 404, folder
    with pytest.raises(NotFound):
        uploads.upload_photo(tmp_path / "uploads", "../secret.txt")


def test_a_damaged_upload_is_listed_not_fatal(alex: TestClient, con: sqlite3.Connection, tmp_path: Path) -> None:
    db.set_admin(con, "alex", True)
    folder = tmp_path / "uploads" / "20261201T000000000000Z-0123456789ab"
    folder.mkdir(parents=True)
    (folder / "upload.json").write_text("{not json")
    response = alex.get("/admin/users")
    assert response.status_code == 200 and "Uploads (1)" in response.text and "No photo" in response.text


def test_says_when_keeping_is_off(alex: TestClient, con: sqlite3.Connection) -> None:
    db.set_admin(con, "alex", True)
    assert "KEEP_UPLOADS</code> is false" in alex.get("/admin/users").text  # make_config leaves it off
