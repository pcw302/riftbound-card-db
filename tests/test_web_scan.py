"""Scanning in the web app: upload, review, search, save. No AI models: the scanner runs the
real scan_photo with the classic detector and a fake embedder on generated photos."""

import dataclasses
import hashlib
import io
import json
import re
import time
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from conftest import fake_tcgcsv, HalvesEmbedder, fake_card, make_card, write_raw
from riftbound_card_db.catalog.build import build_db
from riftbound_card_db.catalog.checks import validate_raw
from riftbound_card_db.collection import db
from riftbound_card_db.collection.scan import ScannedCard, scan_photo
from riftbound_card_db.web import scanning
from riftbound_card_db.web.app import create_app
from riftbound_card_db.web.auth import Account
from riftbound_card_db.vision.detect import ClassicDetector
from riftbound_card_db.vision.index import Entry, Index
from riftbound_card_db.vision.synthetic import simulate_scene
from riftbound_card_db.catalog.prices import build_prices, fetch_prices
from web_helpers import FakeGoogle, make_config, sign_in

COLOURS = [(200, 40, 40), (40, 160, 60), (50, 70, 200)]


class FakeScanner:
    """scan_photo without AI models. c1 and c4 share a picture (like a normal and a Metal printing)."""

    def __init__(self, catalog_db: Path) -> None:
        self.catalog_db = catalog_db
        entries = [Entry("c1.jpg", ["c1", "c4"], False), Entry("c2.jpg", ["c2"], False), Entry("c3.jpg", ["c3"], False)]
        self.index = Index(embeddings=HalvesEmbedder().embed([fake_card(c) for c in COLOURS]), entries=entries)
        self.unsure_first = False

    def scan(self, photo: Image.Image) -> list[ScannedCard]:
        cards = scan_photo(photo, self.index, HalvesEmbedder(), self.catalog_db, ClassicDetector())
        if self.unsure_first:
            cards[0].confident = False
        return cards

    def reload(self) -> None:  # nothing to reload: the fake models never change
        pass


@pytest.fixture
def scanner(tmp_path: Path) -> FakeScanner:
    cards = [make_card(1, name="Red Knight"), make_card(2, name="Green Wisp"), make_card(3, name="Blue Golem"),
             make_card(4, name="Red Knight (Metal)", **{"media.image_url": "https://example.com/c1.png"})]
    build_db(validate_raw(write_raw(tmp_path / "raw", cards)), tmp_path / "catalog.db")
    return FakeScanner(tmp_path / "catalog.db")


@pytest.fixture
def client(tmp_path: Path, google: FakeGoogle, scanner: FakeScanner) -> TestClient:
    client = TestClient(create_app(make_config(tmp_path), login=google, scanner=scanner))
    sign_in(client)  # as alex
    return client


def photo_of(colours: list[tuple[int, int, int]]) -> bytes:
    photo, _ = simulate_scene([fake_card(c) for c in colours], np.random.default_rng(3), light_table=True)
    buffer = io.BytesIO()
    photo.save(buffer, "JPEG", quality=92)
    return buffer.getvalue()


def upload(client: TestClient, data: bytes, name: str = "table.jpg") -> str:
    """Upload a photo and return the review page's address."""
    response = client.post("/scan", files={"photo": (name, data, "image/jpeg")}, follow_redirects=False)
    assert response.status_code == 303, response.text
    return str(response.headers["location"])


def card_number(review_html: str, name: str) -> int:
    """Which card number on the review page has `name` as its best guess."""
    for number, section in re.findall(r'id="card-(\d+)">(.*?)</section>', review_html, re.S):
        first_option = re.search(r'<label class="choice">.*?<span>([^<(]+)', section, re.S)
        if first_option and first_option.group(1).strip() == name:
            return int(number)
    raise AssertionError(f"{name} is not a best guess")


def owned(tmp_path: Path) -> dict[str, int]:
    con = db.connect(tmp_path / "collection.db")
    alex = db.user_id(con, "alex")
    return db.collection(con, alex, alex)


def test_scan_page(client: TestClient) -> None:
    text = client.get("/scan").text
    assert 'capture="environment"' in text and 'enctype="multipart/form-data"' in text
    assert "<b>0</b><span>cards</span>" in text


def test_upload_shows_a_review(client: TestClient) -> None:
    address = upload(client, photo_of(COLOURS))
    assert re.fullmatch(r"/scans/[\w-]+", address)
    text = client.get(address).text
    assert "3 cards found, 3 confident." in text
    assert text.count('class="panel review-card"') == 3
    assert "How: matched by its picture" in text
    red = card_number(text, "Red Knight")
    assert "Red Knight (Metal) (TST #4, Common)" in text and "same picture" in text
    crop = client.get(f"{address}/card-{red}.jpg")
    assert crop.headers["content-type"] == "image/jpeg" and Image.open(io.BytesIO(crop.content)).size == (372, 520)


def test_an_unsure_card_is_amber(client: TestClient, scanner: FakeScanner) -> None:
    scanner.unsure_first = True
    text = client.get(upload(client, photo_of(COLOURS))).text
    assert "3 cards found, 2 confident. Check the cards marked in amber" in text
    assert 'class="panel review-card unsure" id="card-1"' in text and "Check this one" in text


def test_save_adds_the_chosen_cards(client: TestClient, tmp_path: Path) -> None:
    address = upload(client, photo_of(COLOURS))
    text = client.get(address).text
    red, green = card_number(text, "Red Knight"), card_number(text, "Green Wisp")
    response = client.post(address, data={f"choice-{red}": "c4", f"choice-{green}": "skip", "action": "save"})
    assert response.url.path == "/collection"
    assert "Scan saved: 2 cards added" in response.text
    assert owned(tmp_path) == {"c3": 1, "c4": 1}
    con = db.connect(tmp_path / "collection.db")
    assert con.execute("SELECT count(*), count(chosen_id) FROM scan_cards").fetchone() == (3, 2)
    assert len(list((tmp_path / "scans").iterdir())) == 1  # the photo is kept with the scan
    # The review is gone: refreshing or posting again can't add the cards twice.
    assert client.get(address).status_code == 404
    assert client.post(address, data={"action": "save"}).status_code == 404
    assert owned(tmp_path) == {"c3": 1, "c4": 1}


def test_search_adds_choices_and_keeps_the_others(client: TestClient, tmp_path: Path) -> None:
    address = upload(client, photo_of(COLOURS))
    text = client.get(address).text
    red, green = card_number(text, "Red Knight"), card_number(text, "Green Wisp")
    response = client.post(
        address, data={f"choice-{green}": "skip", f"search-{red}": "golem", "action": f"search-{red}"},
        follow_redirects=False,
    )
    assert response.headers["location"] == f"{address}#card-{red}"
    text = client.get(address).text
    assert 'value="golem"' in text
    assert f'name="choice-{red}" value="c3" checked' in text  # the search result is chosen
    assert f'name="choice-{green}" value="skip" checked' in text  # the other choice was kept

    response = client.post(address, data={f"search-{red}": "zzz", "action": f"search-{red}"})
    assert "No card name contains “zzz”" in response.text


def test_a_choice_that_was_not_offered_is_ignored(client: TestClient, tmp_path: Path) -> None:
    address = upload(client, photo_of(COLOURS[:1]))
    client.post(address, data={"choice-1": "made-up", "action": "save"})  # not one of the choices offered
    assert owned(tmp_path) == {"c1": 1}


def test_another_users_review_is_not_found(client: TestClient, google: FakeGoogle) -> None:
    address = upload(client, photo_of(COLOURS))
    google.account = Account("google-2", "sam@example.com", email_verified=True)
    sam = TestClient(client.app)
    sign_in(sam)
    assert sam.get(address).status_code == 404
    assert sam.get(f"{address}/card-1.jpg").status_code == 404
    assert sam.post(address, data={"action": "save"}).status_code == 404


@pytest.mark.parametrize("token", ["%2E%2E", "nope", "a.b"])  # %2E%2E = ".."
def test_bad_review_addresses(client: TestClient, token: str) -> None:
    assert client.get(f"/scans/{token}").status_code == 404


def test_a_photo_without_cards_gives_tips(client: TestClient) -> None:
    response = client.post("/scan", files={"photo": ("empty.jpg", photo_of([]), "image/jpeg")})
    assert response.status_code == 400
    assert "No card was detected" in response.text and "not touching" in response.text


def test_a_file_that_is_not_a_photo(client: TestClient) -> None:
    response = client.post("/scan", files={"photo": ("notes.jpg", b"not a photo", "image/jpeg")})
    assert response.status_code == 400 and "Use a JPG, PNG or HEIC photo." in response.text


def test_scanning_without_models_says_how_to_fix(tmp_path: Path, google: FakeGoogle) -> None:
    client = TestClient(create_app(make_config(tmp_path), login=google))
    sign_in(client)
    response = client.post("/scan", files={"photo": ("table.jpg", b"x", "image/jpeg")})
    assert response.status_code == 400 and "riftbound-card-db web" in response.text


def test_old_unfinished_reviews_are_removed(tmp_path: Path) -> None:
    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    new.mkdir()
    scanning.pending_scans(tmp_path).remove_old(now=time.time() + 2 * 24 * 60 * 60 - 60)  # nearly 2 days later
    assert not old.exists() and not new.exists()
    new.mkdir()
    scanning.pending_scans(tmp_path).remove_old()
    assert new.exists()


def test_finish_is_preset_and_can_be_changed(client: TestClient, tmp_path: Path) -> None:
    # test_prices' fake tcgcsv: c1 is sold normal and foil, c2 (Green Wisp) only in foil.
    build_prices(fetch_prices(tmp_path / "raw_prices", fake_tcgcsv()), tmp_path / "prices.db")
    address = upload(client, photo_of(COLOURS))
    text = client.get(address).text
    red, green = card_number(text, "Red Knight"), card_number(text, "Green Wisp")
    assert f'name="finish-{green}" value="foil" checked' in text  # only printed in foil
    assert f'name="finish-{red}" value="normal" checked' in text
    # Red is marked foil by hand. Green is changed to normal, which doesn't exist for it,
    # so it's still saved as foil. Blue (no price) keeps the default, normal.
    client.post(address, data={f"finish-{red}": "foil", f"finish-{green}": "normal", "action": "save"})
    con = db.connect(tmp_path / "collection.db")
    alex = db.user_id(con, "alex")
    assert db.collection_finishes(con, alex, alex) == {"c1": {"foil": 1}, "c2": {"foil": 1}, "c3": {"normal": 1}}


def keeping_client(tmp_path: Path, google: FakeGoogle, scanner: FakeScanner) -> TestClient:
    config = dataclasses.replace(make_config(tmp_path), keep_uploads=True)
    client = TestClient(create_app(config, login=google, scanner=scanner))
    sign_in(client)
    return client


def test_uploads_are_not_kept_by_default(client: TestClient, tmp_path: Path) -> None:
    upload(client, photo_of(COLOURS))
    assert not (tmp_path / "uploads").exists()


def test_keep_uploads_keeps_the_photo_and_what_was_found(tmp_path: Path, google: FakeGoogle, scanner: FakeScanner) -> None:
    client = keeping_client(tmp_path, google, scanner)
    data = photo_of(COLOURS)
    upload(client, data)  # kept even though the review is never saved
    [folder] = list((tmp_path / "uploads").iterdir())
    assert (folder / "photo.jpg").read_bytes() == data
    record = json.loads((folder / "upload.json").read_text())
    assert record["outcome"] == "cards found" and record["error"] is None
    assert record["photo_sha256"] == hashlib.sha256(data).hexdigest()
    assert sorted(card["predicted_id"] for card in record["cards"]) == ["c1", "c2", "c3"]
    assert all(len(card["corners"]) == 4 for card in record["cards"])


def test_keep_uploads_keeps_photos_with_no_card(tmp_path: Path, google: FakeGoogle, scanner: FakeScanner) -> None:
    client = keeping_client(tmp_path, google, scanner)
    buffer = io.BytesIO()
    Image.new("RGB", (800, 600), (230, 230, 230)).save(buffer, "PNG")  # an empty table
    response = client.post("/scan", files={"photo": ("empty.png", buffer.getvalue(), "image/png")})
    assert response.status_code == 400 and "No card was detected" in response.text  # the user still sees the error
    [folder] = list((tmp_path / "uploads").iterdir())
    record = json.loads((folder / "upload.json").read_text())
    assert (folder / "photo.png").is_file()
    assert record["outcome"] == "error" and "No card was detected" in record["error"] and record["cards"] == []
