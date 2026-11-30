"""The Cards page (/cards) and the catalog's card page (/cards/{id}), signed in through the fake Google."""

import re
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import BASE_SET, make_card, write_raw
from riftbound_card_db.catalog import browse
from riftbound_card_db.catalog.build import build_db
from riftbound_card_db.catalog.checks import validate_raw
from riftbound_card_db.collection import db
from riftbound_card_db.web.app import create_app
from web_helpers import FakeGoogle, make_config, sign_in


@pytest.fixture
def con(tmp_path: Path) -> sqlite3.Connection:
    cards = [make_card(1, name="Loyal Pup", **{"classification.domain": ["Calm"]}),
             make_card(2, name="Fury Bolt", **{"classification.type": "Spell", "text.plain": "Deal 3 to a unit."})]
    build_db(validate_raw(write_raw(tmp_path / "raw", cards, total=2)), tmp_path / "catalog.db")
    return db.connect(tmp_path / "collection.db")


@pytest.fixture
def alex(tmp_path: Path, google: FakeGoogle, con: sqlite3.Connection) -> TestClient:
    """alex is signed in and owns 2 Loyal Pup (c1), and no Fury Bolt (c2)."""
    client = TestClient(create_app(make_config(tmp_path), login=google))
    sign_in(client)
    alex_id = db.user_id(con, "alex")
    db.add_cards(con, alex_id, alex_id, ["c1", "c1"], tmp_path / "catalog.db")
    return client


def tile_names(html: str) -> list[str]:
    """Names on the Cards page, whose tiles are the picture alone: each link's hover title."""
    return re.findall(r'<a class="tile compact" title="([^"]+)"', html)


def test_the_cards_page_lists_every_card_and_marks_owned_ones(alex: TestClient) -> None:
    response = alex.get("/cards")
    assert response.status_code == 200
    assert tile_names(response.text) == ["Loyal Pup", "Fury Bolt"]
    assert '<div class="meta">' not in response.text  # picture-only tiles: the details are a tap away
    assert "2 cards · you own 1" in response.text
    assert "Owned ×2" in response.text  # only Loyal Pup
    assert 'href="/cards" class="active" aria-current="page"' in response.text  # the nav tab
    assert "<h2" not in response.text.split('class="catalog-results"')[1]  # one grid, no section breaks


def test_filters_come_from_the_address(alex: TestClient) -> None:
    assert tile_names(alex.get("/cards?domain=Calm").text) == ["Loyal Pup"]
    assert tile_names(alex.get("/cards?owned=missing").text) == ["Fury Bolt"]
    assert tile_names(alex.get("/cards?q=unit&in_text=1").text) == ["Fury Bolt"]
    empty = alex.get("/cards?type=Gear")
    assert tile_names(empty.text) == [] and "No cards match these filters" in empty.text
    assert alex.get("/cards?type=Nonsense&page=x").status_code == 200  # dropped, not refused


def test_pages_have_what_the_infinite_scroll_reads(alex: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """The page script appends `#catalog-grid > .tile` from the page that `#pager`'s Next link
    points to; tiles link back to the list without `page`, since it then starts at the top."""
    # One card per page. `size=PAGE_SIZE` is fixed when page_of is defined, so set the default itself.
    monkeypatch.setattr(browse.page_of, "__defaults__", (1,))
    first = alex.get("/cards?domain=Calm&domain=Fury&page=1").text
    assert 'id="catalog-grid"' in first and 'id="pager"' in first
    assert 'href="/cards?domain=Calm&amp;domain=Fury&amp;page=2" rel="next"' in first
    assert "page%3D" not in first  # no back link keeps the page number
    last = alex.get("/cards?domain=Calm&domain=Fury&page=2").text
    assert tile_names(last) == ["Fury Bolt"] and '" rel="next">' not in last  # no Next link (the script names rel="next" too)


def test_a_catalog_card_shows_how_many_you_own(alex: TestClient) -> None:
    owned = alex.get("/cards/c1")
    assert "You own <b>2</b> copies" in owned.text
    assert "← All cards" in owned.text
    missing = alex.get("/cards/c2")
    assert "You don't own this card yet" in missing.text
    assert "Deal 3 to a unit." in missing.text  # the rules text
    assert alex.get("/cards/nope").status_code == 404


def test_tiles_link_back_to_the_same_filtered_list(alex: TestClient) -> None:
    html = alex.get("/cards?domain=Calm").text
    assert 'href="/cards/c1?back=domain%3DCalm"' in html
    assert 'href="/cards?domain=Calm">← All cards' in alex.get("/cards/c1?back=domain%3DCalm").text
    # A crafted back can only ever change the query of /cards, never send you elsewhere.
    assert 'href="/cards">← All cards' in alex.get("/cards/c1?back=https://evil.example").text
    assert 'href="/cards?a=%2F%2Fevil.example">' in alex.get("/cards/c1?back=a%3D//evil.example").text


def test_plus_on_a_catalog_card_adds_to_your_collection(alex: TestClient, con: sqlite3.Connection) -> None:
    response = alex.post("/cards/c2?back=owned%3Dmissing", data={"change": "add", "finish": "normal"},
                         follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/cards/c2?back=owned%3Dmissing"
    alex_id = db.user_id(con, "alex")
    assert db.collection(con, alex_id, alex_id) == {"c1": 2, "c2": 1}
    assert "You own <b>1</b> copy" in alex.get("/cards/c2").text
    # From another site the change is refused (deps.same_origin).
    assert alex.post("/cards/c2", data={"change": "add"}, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403


def test_the_cards_page_needs_sign_in(tmp_path: Path, google: FakeGoogle, con: sqlite3.Connection) -> None:
    client = TestClient(create_app(make_config(tmp_path), login=google))
    response = client.get("/cards", follow_redirects=False)
    assert response.status_code in (302, 303, 307) and "/login" in response.headers["location"]


def test_a_basic_rune_is_one_tile_and_its_page_counts_every_printing(tmp_path: Path, google: FakeGoogle) -> None:
    new_set = dict(BASE_SET, set_id="NEW", name="New Set", published_on="2027-01-01T00:00:00", card_count=1)
    cards = [make_card(1, name="Fury Rune", **{"classification.type": "Rune"}),
             make_card(2, name="Fury Rune", **{"classification.type": "Rune", "set.set_id": "NEW"})]
    build_db(validate_raw(write_raw(tmp_path / "raw", cards, sets=[dict(BASE_SET, card_count=1), new_set], total=2)),
             tmp_path / "catalog.db")
    con = db.connect(tmp_path / "collection.db")
    client = TestClient(create_app(make_config(tmp_path), login=google))
    sign_in(client)
    alex_id = db.user_id(con, "alex")
    db.add_cards(con, alex_id, alex_id, ["c1", "c1", "c2"], tmp_path / "catalog.db")
    html = client.get("/cards").text
    assert tile_names(html) == ["Fury Rune"] and "Owned ×3" in html
    page = client.get("/cards/c2").text  # the newest printing
    assert "You own <b>1</b> copy" in page and "<b>3</b> in all" in page
