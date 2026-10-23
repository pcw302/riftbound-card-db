"""Bulk add in the web app: paste a list or upload a CSV, check the preview, add the cards."""

import re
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

LIST = "3x OGN-251\nJinx - Loose Cannon foil\nLunar Bon\nPikachu\n"


@pytest.fixture
def client(tmp_path: Path, google: FakeGoogle) -> TestClient:
    cards = [
        make_card(1, name="Jinx - Loose Cannon (Metal)", riftbound_id="opp-251-298"),
        make_card(2, name="Jinx - Loose Cannon", riftbound_id="opp-251-298"),
        make_card(3, name="Jinx - Loose Cannon", riftbound_id="ogn-251-298"),
        make_card(7, name="Lunar Boon", riftbound_id="unl-125-219", tcgplayer_id="777"),
    ]
    build_db(validate_raw(write_raw(tmp_path / "raw", cards)), tmp_path / "catalog.db")
    client = TestClient(create_app(make_config(tmp_path), login=google))
    sign_in(client)  # as alex
    return client


def collection_of(tmp_path: Path, name: str = "alex") -> dict[str, dict[str, int]]:
    con = db.connect(tmp_path / "collection.db")
    owner = db.user_id(con, name)
    return db.collection_finishes(con, owner, owner)


def paste(client: TestClient, text: str = LIST) -> str:
    """Send a pasted list and return the preview page's address."""
    response = client.post("/add", data={"list": text}, follow_redirects=False)
    assert response.status_code == 303, response.text
    return str(response.headers["location"])


def rows(html: str) -> dict[int, str]:
    """{row number: the row's HTML} on the preview page."""
    return {int(n): body for n, body in re.findall(r'id="row-(\d+)"(.*?)</section>', html, re.S)}


def test_add_page_has_a_list_box_and_a_file_upload(client: TestClient) -> None:
    html = client.get("/add").text
    assert '<textarea name="list"' in html
    assert 'type="file" name="file"' in html


def test_preview_marks_each_line(client: TestClient) -> None:
    html = client.get(paste(client)).text
    assert "4 lines" in html and "1 exact" in html and "2 to check" in html and "1 not found" in html
    shown = rows(html)
    assert "Exact" in shown[1]
    assert "Check" in shown[2] and "Did you mean" not in shown[2]
    assert "Did you mean" in shown[3]
    assert "Not found" in shown[4]


def test_adding_saves_best_guesses_and_skips_the_rest(client: TestClient, tmp_path: Path) -> None:
    preview = paste(client)
    response = client.post(preview, data={"action": "save"}, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/collection?imported=4"
    # Line 1 by code, line 2's likeliest printing in foil; the close name and the unknown are skipped.
    assert collection_of(tmp_path) == {"c3": {"normal": 3, "foil": 1}}
    con = db.connect(tmp_path / "collection.db")
    alex = db.user_id(con, "alex")
    [record] = db.recent_imports(con, alex, alex)
    assert (record.source, record.line_count, record.copies) == ("text", 4, 4)
    assert client.get(preview).status_code == 404  # the preview is gone once added


def test_rows_can_be_changed_before_adding(client: TestClient, tmp_path: Path) -> None:
    preview = paste(client)
    client.post(preview, data={
        "choice-1": "skip",
        "choice-2": "c1", "quantity-2": "2", "finish-2": "normal",
        "choice-3": "c7",  # yes, I meant Lunar Boon
        "action": "save",
    })
    assert collection_of(tmp_path) == {"c1": {"normal": 2}, "c7": {"normal": 1}}


def test_bad_quantities_and_unoffered_cards_are_ignored(client: TestClient, tmp_path: Path) -> None:
    preview = paste(client, "OGN-251\n")
    client.post(preview, data={"choice-1": "c7", "quantity-1": "1000", "finish-1": "shiny", "action": "save"})
    assert collection_of(tmp_path) == {"c3": {"normal": 1}}  # c7 was never offered for this line


def test_search_offers_more_cards_for_a_line(client: TestClient, tmp_path: Path) -> None:
    preview = paste(client)
    response = client.post(preview, data={"search-4": "lunar", "action": "search-4"}, follow_redirects=False)
    assert response.headers["location"] == f"{preview}#row-4"
    assert "Lunar Boon" in rows(client.get(preview).text)[4]
    client.post(preview, data={"choice-3": "skip", "action": "save"})
    assert collection_of(tmp_path)["c7"] == {"normal": 1}  # searched for, so chosen


def test_csv_upload(client: TestClient, tmp_path: Path) -> None:
    data = b"Quantity,Name,Printing,Product ID\n2,Lunar Boon,Foil,777\n"
    response = client.post("/add", files={"file": ("export.csv", data, "text/csv")}, data={"list": ""},
                           follow_redirects=False)
    client.post(str(response.headers["location"]), data={"action": "save"})
    assert collection_of(tmp_path) == {"c7": {"foil": 2}}


def test_an_empty_list_explains_what_to_do(client: TestClient) -> None:
    response = client.post("/add", data={"list": "  \n# just a comment\n"})
    assert response.status_code == 400
    assert "Paste one card per line" in response.text


def test_someone_elses_preview_is_not_found(client: TestClient, google: FakeGoogle) -> None:
    preview = paste(client)
    client.post("/logout")
    google.account = Account("google-2", "sam@example.com", email_verified=True)
    sign_in(client)
    assert client.get(preview).status_code == 404
    assert client.post(preview, data={"action": "save"}).status_code == 404


# --- Fill in a set -----------------------------------------------------------------------


def test_add_page_links_to_each_set(client: TestClient) -> None:
    assert 'href="/add/set/TST"' in client.get("/add").text


def test_set_page_has_a_normal_and_foil_box_per_card(client: TestClient) -> None:
    html = client.get("/add/set/TST").text
    for card_id in ("c1", "c2", "c3", "c7"):
        assert f'name="normal-{card_id}"' in html and f'name="foil-{card_id}"' in html


def test_filling_in_a_set_adds_the_counts(client: TestClient, tmp_path: Path) -> None:
    response = client.post("/add/set/TST", data={"normal-c3": "2", "foil-c7": "1", "normal-c1": "", "foil-c1": "0"},
                           follow_redirects=False)
    assert response.headers["location"] == "/collection?imported=3"
    assert collection_of(tmp_path) == {"c3": {"normal": 2}, "c7": {"foil": 1}}
    con = db.connect(tmp_path / "collection.db")
    alex = db.user_id(con, "alex")
    assert db.recent_imports(con, alex, alex)[0].source == "set"


def test_set_page_shows_what_you_already_have(client: TestClient) -> None:
    client.post("/add/set/TST", data={"normal-c3": "2"})
    assert "You have 2" in client.get("/add/set/TST").text


def test_set_counts_must_be_numbers(client: TestClient, tmp_path: Path) -> None:
    response = client.post("/add/set/TST", data={"normal-c3": "two"})
    assert response.status_code == 400
    assert "0 to 999" in response.text
    assert client.post("/add/set/TST", data={"normal-c3": ""}).status_code == 400  # nothing filled in
    assert collection_of(tmp_path) == {}


def test_unknown_set_is_not_found(client: TestClient) -> None:
    assert client.get("/add/set/NOPE").status_code == 404
    assert client.post("/add/set/NOPE", data={"normal-c3": "1"}).status_code == 404


def test_cards_from_another_set_are_ignored(client: TestClient, tmp_path: Path) -> None:
    client.post("/add/set/TST", data={"normal-c3": "1", "normal-zzz": "5"})
    assert collection_of(tmp_path) == {"c3": {"normal": 1}}


# --- Recent imports and undo -------------------------------------------------------------


def import_id(tmp_path: Path) -> int:
    con = db.connect(tmp_path / "collection.db")
    alex = db.user_id(con, "alex")
    return db.recent_imports(con, alex, alex)[0].id


def test_settings_lists_recent_imports_with_undo(client: TestClient, tmp_path: Path) -> None:
    client.post(paste(client, "2 OGN-251\n"), data={"action": "save"})
    html = client.get("/settings").text
    assert "Recent imports" in html and "2 copies" in html
    assert f'action="/undo-import/{import_id(tmp_path)}"' in html


def test_undo_removes_the_imported_copies(client: TestClient, tmp_path: Path) -> None:
    client.post(paste(client, "2 OGN-251\n"), data={"action": "save"})
    response = client.post(f"/undo-import/{import_id(tmp_path)}", follow_redirects=False)
    assert response.headers["location"] == "/settings?undone=2"
    assert collection_of(tmp_path) == {}
    html = client.get("/settings?undone=2").text
    assert "Undone" in html and "2 copies removed" in html
    assert f'action="/undo-import/' not in html  # can't be undone twice


def test_someone_else_cannot_undo_my_import(client: TestClient, google: FakeGoogle, tmp_path: Path) -> None:
    client.post(paste(client, "OGN-251\n"), data={"action": "save"})
    number = import_id(tmp_path)
    client.post("/logout")
    google.account = Account("google-2", "sam@example.com", email_verified=True)
    sign_in(client)
    assert client.post(f"/undo-import/{number}").status_code == 404
    assert collection_of(tmp_path) == {"c3": {"normal": 1}}
