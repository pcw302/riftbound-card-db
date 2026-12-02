"""Sharing in the web app: someone else's collection, the card page's copies stepper,
the Shared list and the sharing form. Two people sign in through the fake Google."""

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import fake_tcgcsv, make_card, write_raw
from riftbound_card_db.catalog.build import build_db
from riftbound_card_db.catalog.checks import validate_raw
from riftbound_card_db.collection import db
from riftbound_card_db.web.app import create_app
from riftbound_card_db.web.deps import avatar_colour
from riftbound_card_db.web.auth import Account
from riftbound_card_db.web.config import no_login_config
from web_helpers import LOCAL, FakeGoogle, make_config, sign_in


@pytest.fixture
def con(tmp_path: Path) -> sqlite3.Connection:
    cards = [make_card(1, name="Loyal Pup"), make_card(2, name="Fury Bolt")]
    build_db(validate_raw(write_raw(tmp_path / "raw", cards)), tmp_path / "catalog.db")
    return db.connect(tmp_path / "collection.db")


@pytest.fixture
def alex(tmp_path: Path, google: FakeGoogle, con: sqlite3.Connection) -> TestClient:
    """alex is signed in and owns 2 Loyal Pup."""
    client = TestClient(create_app(make_config(tmp_path), login=google))
    sign_in(client)
    alex_id = db.user_id(con, "alex")
    db.add_cards(con, alex_id, alex_id, ["c1", "c1"], tmp_path / "catalog.db")
    return client


@pytest.fixture
def sam(alex: TestClient, google: FakeGoogle) -> TestClient:
    """sam is signed in too, in another browser (same app, own cookies)."""
    google.account = Account("google-2", "sam@example.com", email_verified=True)
    client = TestClient(alex.app)
    sign_in(client)
    return client


def alex_cards(con: sqlite3.Connection) -> dict[str, int]:
    alex_id = db.user_id(con, "alex")
    return db.collection(con, alex_id, alex_id)


def test_an_unshared_collection_is_forbidden(sam: TestClient) -> None:
    response = sam.get("/u/alex")
    assert response.status_code == 403
    assert "alex hasn&#39;t shared their collection with you." in response.text
    assert sam.get("/u/alex/cards/c1").status_code == 403
    assert "Nobody has shared a collection with you yet" in sam.get("/shared").text


def test_view_only_hides_the_edit_controls(alex: TestClient, sam: TestClient, con: sqlite3.Connection) -> None:
    assert alex.post("/share", data={"viewer": "sam", "level": "view"}).url.path == "/settings"
    shared = sam.get("/shared").text
    assert 'href="/u/alex"' in shared and "2 cards · 1 unique" in shared and '<span class="badge view">View</span>' in shared

    page = sam.get("/u/alex").text
    assert "alex&#39;s collection" in page and "View only" in page
    assert 'href="/u/alex/cards/c1"' in page

    card = sam.get("/u/alex/cards/c1").text
    assert "Loyal Pup" in card and 'class="stepper"' not in card and "View only" in card
    assert sam.post("/u/alex/cards/c1", data={"change": "add"}).status_code == 403
    assert alex_cards(con) == {"c1": 2}


def test_edit_access_changes_the_owners_collection(alex: TestClient, sam: TestClient, con: sqlite3.Connection) -> None:
    alex.post("/share", data={"viewer": "sam", "level": "edit"})
    assert '<span class="badge edit">Edit</span>' in sam.get("/u/alex").text
    response = sam.post("/u/alex/cards/c2", data={"change": "add"})
    assert response.url.path == "/u/alex/cards/c2" and 'class="stepper"' in response.text
    assert alex_cards(con) == {"c1": 2, "c2": 1}
    sam.post("/u/alex/cards/c2", data={"change": "remove"})
    page = sam.get("/u/alex/cards/c2").text  # still shown at 0, so "+" can undo a mistake
    assert "<output aria-live=\"polite\">0</output>" in page and 'value="remove" aria-label="One fewer normal" disabled' in page
    assert alex_cards(con) == {"c1": 2}


def test_my_own_card_page_has_the_stepper(alex: TestClient, con: sqlite3.Connection) -> None:
    alex.post("/u/alex/cards/c1", data={"change": "remove"})
    assert alex_cards(con) == {"c1": 1}
    assert 'href="/collection"' in alex.get("/u/alex/cards/c1").text  # back to My collection


def test_my_own_address_goes_to_my_collection(alex: TestClient) -> None:
    response = alex.get("/u/alex?sort=qty", follow_redirects=False)
    assert response.headers["location"] == "/collection?sort=qty"


@pytest.mark.parametrize("path", ["/u/nobody", "/u/alex/cards/no-such-card"])
def test_unknown_user_or_card(alex: TestClient, path: str) -> None:
    assert alex.get(path).status_code == 404


def test_settings_lists_changes_and_removes_shares(alex: TestClient, sam: TestClient) -> None:
    assert "Your collection is private" in alex.get("/settings").text
    alex.post("/share", data={"viewer": "sam", "level": "view"})
    alex.post("/share", data={"viewer": "sam", "level": "edit"})
    assert '<option value="edit" selected>Edit</option>' in alex.get("/settings").text
    alex.post("/share", data={"viewer": "sam", "level": "edit", "remove": "yes"})
    assert "Your collection is private" in alex.get("/settings").text
    assert sam.get("/u/alex").status_code == 403


@pytest.mark.parametrize(
    ("viewer", "message"),
    [("nobody", "User not found."), ("alex", "can&#39;t share a collection with its owner")],
)
def test_sharing_mistakes_are_shown_on_the_form(alex: TestClient, viewer: str, message: str) -> None:
    response = alex.post("/share", data={"viewer": viewer, "level": "view"})
    assert response.status_code == 400
    assert message in response.text and "Share with someone" in response.text


def test_test_mode_can_switch_user(tmp_path: Path, con: sqlite3.Connection) -> None:
    db.add_user(con, "sam")
    client = TestClient(create_app(no_login_config("me", tmp_path)), base_url=LOCAL)
    assert "using the app as <b" in client.get("/settings").text
    client.post("/test-user", data={"name": "sam"})
    assert ">sam</b>." in client.get("/settings").text
    assert client.post("/test-user", data={"name": "nobody"}).status_code == 400


def test_switching_user_needs_test_mode(alex: TestClient) -> None:
    assert alex.post("/test-user", data={"name": "me"}).status_code == 404


def test_avatar_colours_are_stable() -> None:
    assert avatar_colour("alex") == avatar_colour("alex")
    assert avatar_colour("alex").startswith("var(--")


def test_card_page_prices_and_a_stepper_per_finish(alex: TestClient, tmp_path: Path, con: sqlite3.Connection) -> None:
    from riftbound_card_db.catalog.prices import build_prices, fetch_prices
    # fake_tcgcsv: c1 normal $0.25 and foil $3.50; c2 foil only, $120

    page = alex.get("/u/alex/cards/c1").text
    assert "No prices yet" in page

    build_prices(fetch_prices(tmp_path / "raw_prices", fake_tcgcsv()), tmp_path / "prices.db")
    alex.post("/u/alex/cards/c1", data={"change": "add", "finish": "foil"})
    page = alex.get("/u/alex/cards/c1").text
    assert "× $0.25 = $0.50" in page and "× $3.50 = $3.50" in page  # 2 normal + 1 foil
    assert "<b>$3.50</b> <span class=\"muted small\">market · $2.00–$9.00 listed" in page
    assert 'href="https://www.tcgplayer.com/product/1001"' in page and "updated 21 Oct 2026" in page
    alex_id = db.user_id(con, "alex")
    assert db.collection_finishes(con, alex_id, alex_id)["c1"] == {"foil": 1, "normal": 2}

    foil_only = alex.get("/u/alex/cards/c2").text
    assert 'id="finish-foil"' in foil_only and 'id="finish-normal"' not in foil_only
    assert "Only sold foil on TCGplayer." in foil_only


def test_change_name_in_settings(alex: TestClient, con: sqlite3.Connection) -> None:
    alex_id = db.user_id(con, "alex")
    assert 'action="/settings/name"' in alex.get("/settings").text
    response = alex.post("/settings/name", data={"name": "AlexTheGreat"}, follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/settings?renamed=1#name"
    text = alex.get(response.headers["location"]).text
    assert "Your name is now AlexTheGreat." in text
    assert db.user_id(con, "AlexTheGreat") == alex_id  # same user, still signed in
    assert alex.get("/collection").status_code == 200


def test_change_name_refusals_are_shown_on_settings(alex: TestClient, sam: TestClient, con: sqlite3.Connection) -> None:
    for wanted, message in [("SAM", "already taken"), ("admin", "reserved"), ("sh1t", "allowed"), ("x", "letters, digits")]:
        response = alex.post("/settings/name", data={"name": wanted})
        assert response.status_code == 400 and message in response.text, wanted
        assert f'value="{wanted}"' in response.text  # what was typed stays in the box
    assert db.find_user_id(con, "alex") is not None  # unchanged


def test_change_name_refuses_another_site(alex: TestClient) -> None:
    response = alex.post("/settings/name", data={"name": "hijacked"}, headers={"Origin": "https://evil.example"})
    assert response.status_code == 403


def test_change_name_is_not_in_test_mode(tmp_path: Path, con: sqlite3.Connection) -> None:
    client = TestClient(create_app(no_login_config("me", tmp_path)), base_url=LOCAL)
    assert 'action="/settings/name"' not in client.get("/settings").text
    assert client.post("/settings/name", data={"name": "newname"}).status_code == 404


def test_a_share_sent_from_another_site_is_refused(alex: TestClient) -> None:
    """Every form that changes something checks where it was sent from (deps.same_origin),
    so another site can't make a signed-in player share their collection."""
    response = alex.post("/share", data={"viewer": "sam", "level": "edit"}, headers={"Origin": "https://evil.example"})
    assert response.status_code == 403
    assert "another site" in response.text


def test_pages_carry_the_security_headers(alex: TestClient) -> None:
    response = alex.get("/settings")
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["Referrer-Policy"] == "same-origin"
