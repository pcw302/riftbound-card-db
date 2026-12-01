"""Thumbnails for the card grids (catalog/images.py make_thumbnails) and how pages use them."""

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from conftest import make_card, write_raw
from riftbound_card_db.catalog.build import build_db
from riftbound_card_db.catalog.checks import validate_raw
from riftbound_card_db.catalog.images import THUMB_SHORT_SIDE, make_thumbnails, thumb_folder
from riftbound_card_db.collection import db
from riftbound_card_db.errors import PipelineError
from riftbound_card_db.web.app import create_app
from web_helpers import FakeGoogle, make_config, sign_in


def picture(path: Path, size: tuple[int, int]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, (200, 40, 40)).save(path, "JPEG")


def test_thumbnails_keep_the_shape_and_are_made_once(tmp_path: Path) -> None:
    images, thumbs = tmp_path / "images", tmp_path / "thumbs"
    picture(images / "portrait.jpg", (372, 520))
    picture(images / "landscape.jpg", (520, 372))  # a battlefield
    assert make_thumbnails(images, thumbs) == 2
    folder = thumb_folder(thumbs)
    assert folder.name == str(THUMB_SHORT_SIDE)  # the size is in the address
    assert Image.open(folder / "portrait.jpg").size == (THUMB_SHORT_SIDE, 363)
    assert Image.open(folder / "landscape.jpg").size == (363, THUMB_SHORT_SIDE)
    assert make_thumbnails(images, thumbs) == 0  # already made: skipped
    assert not list(folder.glob("*.tmp"))


def test_a_damaged_image_is_named(tmp_path: Path) -> None:
    images = tmp_path / "images"
    picture(images / "good.jpg", (372, 520))
    (images / "broken.jpg").write_bytes(b"not a picture")
    with pytest.raises(PipelineError, match="broken.jpg") as error:
        make_thumbnails(images, tmp_path / "thumbs")
    assert "Delete the damaged" in error.value.fix
    assert (thumb_folder(tmp_path / "thumbs") / "good.jpg").is_file()  # the rest were still made


@pytest.fixture
def alex(tmp_path: Path, google: FakeGoogle) -> TestClient:
    """alex owns c1 and c2; both have images, but only c1 has a thumbnail."""
    build_db(validate_raw(write_raw(tmp_path / "raw", [make_card(1), make_card(2)], total=2)), tmp_path / "catalog.db")
    picture(tmp_path / "images" / "c1.jpg", (372, 520))
    picture(tmp_path / "images" / "c2.jpg", (372, 520))
    picture(thumb_folder(tmp_path / "thumbs") / "c1.jpg", (THUMB_SHORT_SIDE, 363))
    client = TestClient(create_app(make_config(tmp_path), login=google))
    sign_in(client)
    con = db.connect(tmp_path / "collection.db")
    alex_id = db.user_id(con, "alex")
    db.add_cards(con, alex_id, alex_id, ["c1", "c2"], tmp_path / "catalog.db")
    return client


def test_grids_show_thumbnails_and_fall_back_to_the_image(alex: TestClient) -> None:
    thumb = f'src="/thumbs/{THUMB_SHORT_SIDE}/c1.jpg"'
    for page in ["/cards", "/collection"]:
        text = alex.get(page).text
        assert thumb in text, page
        assert 'src="/images/c2.jpg"' in text, page  # no thumbnail made yet: the image itself
    assert 'src="/images/c1.jpg"' in alex.get("/cards/c1").text  # the card page shows the full image


def test_pictures_may_be_kept_by_browsers(alex: TestClient) -> None:
    for address in ["/images/c1.jpg", f"/thumbs/{THUMB_SHORT_SIDE}/c1.jpg"]:
        response = alex.get(address)
        assert response.status_code == 200 and "immutable" in response.headers["cache-control"], address
    assert "immutable" not in alex.get("/static/web.css").headers.get("cache-control", "")  # styles change
    assert alex.get("/thumbs/260/missing.jpg").status_code == 404
