"""The deck pages: build a deck from a Legend, change it, see owned / missing, share it, import a list."""

import re
import shutil
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from riftbound_card_db.collection import db
from riftbound_card_db.web.app import create_app
from riftbound_card_db.web.auth import Account
from web_helpers import FakeGoogle, make_config, sign_in

# d1 Jinx Legend (Chaos, Fury); d2 Jinx - Rebel (+ d3 Metal); d4 Jinx, Demolitionist; d5 Vi;
# d7 Fury Brawler; d8 Chaos Trick; d9 Calm Monk; d10-d12 runes; d13-d15 battlefields; d16 Reaver's Row (banned).


@pytest.fixture
def con(tmp_path: Path, deck_catalog_db: Path) -> sqlite3.Connection:
    shutil.copy(deck_catalog_db, tmp_path / "catalog.db")
    return db.connect(tmp_path / "collection.db")


@pytest.fixture
def alex(tmp_path: Path, google: FakeGoogle, con: sqlite3.Connection) -> TestClient:
    """alex is signed in and owns 1 Jinx - Rebel and 1 Metal Jinx - Rebel."""
    client = TestClient(create_app(make_config(tmp_path), login=google))
    sign_in(client)
    alex_id = db.user_id(con, "alex")
    db.add_cards(con, alex_id, alex_id, ["d2", "d3"], tmp_path / "catalog.db")
    return client


@pytest.fixture
def sam(alex: TestClient, google: FakeGoogle) -> TestClient:
    google.account = Account("google-2", "sam@example.com", email_verified=True)
    client = TestClient(alex.app)
    sign_in(client)
    return client


def new_deck(client: TestClient) -> int:
    response = client.post("/decks/new", data={"legend": "d1", "name": "Jinx aggro"}, follow_redirects=False)
    assert response.status_code == 303
    match = re.fullmatch(r"/decks/(\d+)/edit", response.headers["location"])
    assert match
    return int(match.group(1))


def change(client: TestClient, deck_id: int, card_id: str, section: str, how: str = "add", panel: bool = False) -> str:
    response = client.post(f"/decks/{deck_id}/cards", data={"card_id": card_id, "section": section, "change": how},
                           headers={"X-Deck-Panel": "1"} if panel else {})
    assert response.status_code == 200, response.text
    return response.text


def test_build_a_deck(alex: TestClient) -> None:
    assert "Jinx - Loose Cannon" in alex.get("/decks/new").text
    deck_id = new_deck(alex)
    builder = alex.get(f"/decks/{deck_id}/edit").text
    assert "Jinx aggro" in builder and "6/6" not in builder
    assert ">12/12<" in builder  # started with 6 Fury + 6 Chaos runes
    assert "Calm Monk" not in builder  # outside the Legend's domains: hidden by default
    assert "Calm Monk" in alex.get(f"/decks/{deck_id}/edit?all=1").text

    change(alex, deck_id, "d2", "champion")
    panel = change(alex, deck_id, "d7", "main", panel=True)
    assert panel.lstrip().startswith('<div class="deck-panel" id="deck-panel">')  # just the panel, for the script
    assert "<nav" not in panel
    assert "2/40" in panel  # 1 Fury Brawler + the Chosen Champion
    assert "The main deck has 2 of 40 cards" in panel


def test_owned_and_missing_by_name(alex: TestClient) -> None:
    deck_id = new_deck(alex)
    change(alex, deck_id, "d2", "champion")
    for _ in range(2):
        change(alex, deck_id, "d2", "main")
    page = alex.get(f"/decks/{deck_id}").text
    # 3 Jinx - Rebel needed; alex owns the ordinary and the Metal printing: 2 of 3.
    assert "Own 2/3 · need 1" in page
    assert "You own" in page and "<b>2/" in page


def test_impossible_card_is_refused_with_the_builder_shown(alex: TestClient) -> None:
    deck_id = new_deck(alex)
    response = alex.post(f"/decks/{deck_id}/cards", data={"card_id": "d10", "section": "main", "change": "add"})
    assert response.status_code == 400
    assert "Fury Rune is a Rune; it can&#39;t go in the main deck." in response.text
    assert "Runes go in the rune deck." in response.text


def test_banned_card_is_marked(alex: TestClient) -> None:
    deck_id = new_deck(alex)
    panel = change(alex, deck_id, "d16", "battlefield", panel=True)
    assert "Reaver&#39;s Row is banned; replace it." in panel
    assert '<span class="badge danger">Banned</span>' in panel


def test_private_deck_is_hidden_and_public_deck_can_be_copied(alex: TestClient, sam: TestClient) -> None:
    deck_id = new_deck(alex)
    assert sam.get(f"/decks/{deck_id}").status_code == 404
    assert sam.get(f"/decks/{deck_id}/export.txt").status_code == 404
    assert sam.post(f"/decks/{deck_id}/cards", data={"card_id": "d7", "section": "main", "change": "add"}).status_code == 404
    assert "Jinx aggro" not in sam.get("/decks?tab=community").text

    alex.post(f"/decks/{deck_id}/details", data={"name": "Jinx aggro", "description": "Go fast.", "public": "1"})
    assert "Jinx aggro" in sam.get("/decks?tab=community").text
    view = sam.get(f"/decks/{deck_id}").text
    assert "By alex" in view and "Go fast." in view and "Copy to my decks" in view
    assert sam.get(f"/decks/{deck_id}/edit", follow_redirects=False).headers["location"] == f"/decks/{deck_id}"
    refused = sam.post(f"/decks/{deck_id}/cards", data={"card_id": "d7", "section": "main", "change": "add"})
    assert refused.status_code == 403

    copied = sam.post(f"/decks/{deck_id}/copy", follow_redirects=False)
    assert copied.status_code == 303
    assert "Jinx aggro (copy)" in sam.get("/decks").text


def test_import_export_and_delete(alex: TestClient) -> None:
    text = "Legend:\n1 Jinx, Loose Cannon\nMain Deck:\n3 Jinx - Rebel\n3 Fury Brawler\nRunes:\n6 Fury Rune\n6 Chaos Rune\n"
    response = alex.post("/decks/import", data={"text": text, "name": ""}, follow_redirects=False)
    assert response.status_code == 303
    deck_id = int(response.headers["location"].split("/")[2])
    exported = alex.get(f"/decks/{deck_id}/export.txt")
    assert exported.headers["content-disposition"] == 'attachment; filename="Jinx---Loose-Cannon-deck.txt"'
    assert "Champion:\n1 Jinx - Rebel\n" in exported.text  # picked out of the main deck
    assert "Main Deck:\n3 Fury Brawler\n2 Jinx - Rebel\n" in exported.text

    bad = alex.post("/decks/import", data={"text": "3 Jinxx - Rebbel\n", "name": "x"})
    assert bad.status_code == 400 and "didn&#39;t match a card" in bad.text and "Jinxx - Rebbel" in bad.text

    assert alex.post(f"/decks/{deck_id}/delete", follow_redirects=False).headers["location"] == "/decks?deleted=1"
    assert alex.get(f"/decks/{deck_id}").status_code == 404


def test_split_runes_and_list_page(alex: TestClient) -> None:
    deck_id = new_deck(alex)
    change(alex, deck_id, "d10", "rune", "remove")
    assert ">11/12<" in alex.get(f"/decks/{deck_id}/edit").text
    alex.post(f"/decks/{deck_id}/runes", data={"back": "q=jinx"})
    assert ">12/12<" in alex.get(f"/decks/{deck_id}/edit").text
    listing = alex.get("/decks").text
    assert "Jinx aggro" in listing and "Not legal yet" in listing and "Private" in listing


def test_cross_site_post_is_refused(alex: TestClient) -> None:
    deck_id = new_deck(alex)
    response = alex.post(f"/decks/{deck_id}/delete", headers={"Origin": "https://evil.example"})
    assert response.status_code == 403


def test_import_a_deck_code_or_a_link_and_copy_the_code(alex: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from riftbound_card_db.decks import code, links

    monkeypatch.setitem(code.SET_NUMBERS, "TST", 9)  # the test cards' set, so they fit in a code
    deck_code = code.encode({"TST-001": 1, "TST-002": 3, "TST-007": 3, "TST-010": 6, "TST-011": 6}, {"TST-008": 2}, "TST-002")
    response = alex.post("/decks/import", data={"text": deck_code, "name": ""}, follow_redirects=False)
    assert response.status_code == 303
    deck_id = int(response.headers["location"].split("/")[2])
    view = alex.get(f"/decks/{deck_id}").text
    assert f'value="{deck_code}"' in view  # the deck page gives the same code back
    assert "Jinx - Loose Cannon deck" in view

    asked: list[str] = []

    def fake_piltover(url: str) -> str:
        asked.append(url)
        return f'<a href="/deckbuilder?code={deck_code}">Build</a>'

    monkeypatch.setattr(links, "download", fake_piltover)
    link = "https://piltoverarchive.com/decks/view/4884f2cd-e47e-41cf-b705-7df1417259a2"
    assert alex.post("/decks/import", data={"text": link, "name": "From PA"}, follow_redirects=False).status_code == 303
    assert asked == [link] and "From PA" in alex.get("/decks").text

    refused = alex.post("/decks/import", data={"text": "https://riftbound.gg/decks/x", "name": ""})
    assert refused.status_code == 400 and "We can&#39;t read deck links from Riftbound.gg" in refused.text
    assert "https://riftbound.gg/decks/x" in refused.text  # the box keeps what was pasted
