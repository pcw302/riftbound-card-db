"""Trades in the web app: alex proposes, sam answers. Two people sign in through the fake Google."""

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import make_card, write_raw
from riftbound_card_db.catalog.build import build_db
from riftbound_card_db.catalog.checks import validate_raw
from riftbound_card_db.collection import db
from riftbound_card_db.web.app import create_app
from riftbound_card_db.web.auth import Account
from web_helpers import FakeGoogle, make_config, sign_in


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
def sam(alex: TestClient, google: FakeGoogle, tmp_path: Path, con: sqlite3.Connection) -> TestClient:
    """sam signs in too, owns 1 Fury Bolt and shares it (view) with alex."""
    google.account = Account("google-2", "sam@example.com", email_verified=True)
    client = TestClient(alex.app)
    sign_in(client)
    sam_id = db.user_id(con, "sam")
    db.add_cards(con, sam_id, sam_id, ["c2"], tmp_path / "catalog.db")
    assert client.post("/share", data={"viewer": "alex", "level": "view"}).status_code == 200
    return client


def owned(con: sqlite3.Connection, name: str) -> dict[str, int]:
    uid = db.user_id(con, name)
    return db.collection(con, uid, uid)


def pending_trade_id(con: sqlite3.Connection) -> int:
    row = con.execute("SELECT id FROM trade_requests WHERE status = 'pending'").fetchone()
    assert row is not None
    return int(row[0])


def test_propose_and_accept_a_swap(alex: TestClient, sam: TestClient, con: sqlite3.Connection) -> None:
    assert 'href="http://testserver/trades/new/sam"' in alex.get("/trades").text
    composer = alex.get("/trades/new/sam").text
    assert "Loyal Pup" in composer and "Fury Bolt" in composer

    sent = alex.post("/trades/new/sam", data={"offer:normal:c1": "1", "demand:normal:c2": "1"})
    assert sent.url.path == "/trades" and "Proposal sent" in sent.text and "Cancel trade" in sent.text
    assert "Accept trade" in sam.get("/trades").text

    assert sam.post(f"/trades/{pending_trade_id(con)}/accept").url.path == "/trades"
    assert owned(con, "alex") == {"c1": 1, "c2": 1}
    assert owned(con, "sam") == {"c1": 1}


def test_a_mistake_keeps_the_form(alex: TestClient, sam: TestClient) -> None:
    response = alex.post("/trades/new/sam", data={"offer:normal:c1": "5"})
    assert response.status_code == 400
    assert "alex has only 2 normal copies of c1, not 5." in response.text
    assert 'value="5"' in response.text


def test_bad_form_fields_are_refused(alex: TestClient, sam: TestClient) -> None:
    for data in ({"offer:shiny:c1": "1"}, {"gift:normal:c1": "1"}, {"offer:normal:c1": "-1"}, {"offer:normal:nope": "1"}):
        assert alex.post("/trades/new/sam", data=data).status_code == 400


def test_trading_needs_a_share(alex: TestClient, sam: TestClient) -> None:
    assert sam.get("/trades/new/alex").status_code == 403  # alex never shared with sam
    assert sam.post("/trades/new/alex", data={"demand:normal:c1": "1"}).status_code == 403


def test_decline_and_cancel(alex: TestClient, sam: TestClient, con: sqlite3.Connection) -> None:
    alex.post("/trades/new/sam", data={"offer:normal:c1": "1"})
    first = pending_trade_id(con)
    assert alex.post(f"/trades/{first}/accept").status_code == 403  # only sam answers
    assert alex.post(f"/trades/{first}/decline").status_code == 404
    sam.post(f"/trades/{first}/decline")
    assert "Declined" in alex.get("/trades").text

    alex.post("/trades/new/sam", data={"offer:normal:c1": "1"})
    second = pending_trade_id(con)
    assert sam.post(f"/trades/{second}/cancel").status_code == 404  # only alex cancels
    assert alex.post(f"/trades/{second}/cancel").url.path == "/trades"
    assert con.execute("SELECT COUNT(*) FROM trade_requests").fetchone()[0] == 1  # the declined one stays
    assert owned(con, "alex") == {"c1": 2}
