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
# d7 Fury Brawler; d8 Chaos Trick; d9 Calm Monk; d10-d12 runes; d13-d15 battlefields; d16 Reaver's Row (banned);
# d17 Neeko, Blending In; d18-d20 Legends (Vi, Annie, Teemo).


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
    match = re.fullmatch(r"/decks/(\d+)/champion", response.headers["location"])
    assert match
    return int(match.group(1))


def change(client: TestClient, deck_id: int, card_id: str, section: str, how: str = "add", panel: bool = False) -> str:
    response = client.post(f"/decks/{deck_id}/cards", data={"card_id": card_id, "section": section, "change": how},
                           headers={"X-Deck-Panel": "1"} if panel else {})
    assert response.status_code == 200, response.text
    return response.text


def shown(client: TestClient, deck_id: int, query: str) -> set[str]:
    """The card ids in the builder's search results."""
    return set(re.findall(r'data-card="([^"]+)" data-name', client.get(f"/decks/{deck_id}/edit?{query}").text))


def test_builder_filters(alex: TestClient, tmp_path: Path) -> None:
    con = sqlite3.connect(tmp_path / "catalog.db")
    with con:
        con.execute("UPDATE cards SET energy = 2, power = 1")
        con.execute("UPDATE cards SET energy = 5, power = 3 WHERE id = 'd7'")
        con.execute("INSERT INTO card_tags (card_id, tag) VALUES ('d3', 'Sentinel')")  # only the Metal Jinx - Rebel
        con.execute("UPDATE cards SET energy = NULL, power = NULL WHERE type IN ('Rune', 'Battlefield', 'Legend')")
    con.close()
    deck_id = new_deck(alex)
    everything = shown(alex, deck_id, "")
    assert {"d7", "d8"} <= everything
    # Untouched sliders send their ends: nothing may be filtered out.
    assert shown(alex, deck_id, "energy_min=0&energy_max=12&power_min=1&power_max=4") == everything
    assert shown(alex, deck_id, "energy_min=4&energy_max=12") == {"d7"}
    assert shown(alex, deck_id, "energy_min=6&energy_max=4") == {"d7"}  # handles swapped (no JavaScript)
    assert shown(alex, deck_id, "power_min=3&power_max=3") == {"d7"}
    assert "d7" not in shown(alex, deck_id, "energy_min=0&energy_max=3")
    assert shown(alex, deck_id, "tag=Zaun") == {"d2"}
    assert shown(alex, deck_id, "tag=Sentinel") == {"d2"}  # still shown as the ordinary printing

    page = alex.get(f"/decks/{deck_id}/edit?q=jinx&tag=Zaun&energy_min=2&energy_max=5").text
    assert '<span class="filter-count">2</span>' in page and "<output>2–5</output>" in page
    assert f'href="/decks/{deck_id}/edit?q=jinx"' in page  # Clear keeps the search text
    assert "tag=Zaun&amp;energy_min=2" in page  # adding a card returns to the same search
    assert "filter-count" not in alex.get(f"/decks/{deck_id}/edit").text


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
    assert ">1/39<" in panel and ">1/1<" in panel  # 1 Fury Brawler; the Chosen Champion is counted apart
    assert ">0/3<" in panel and "choose exactly" not in panel  # a wrong count is only shown by its counter
    assert ">Not Legal<" in panel and "Constructed" not in panel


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


def test_match_runes_and_list_page(alex: TestClient, tmp_path: Path) -> None:
    con = sqlite3.connect(tmp_path / "catalog.db")
    with con:
        con.execute("UPDATE cards SET power = CASE id WHEN 'd7' THEN 4 WHEN 'd8' THEN 1 END")  # Fury, Chaos
    con.close()
    deck_id = new_deck(alex)
    change(alex, deck_id, "d10", "rune", "remove")
    assert ">11/12<" in alex.get(f"/decks/{deck_id}/edit").text
    change(alex, deck_id, "d7", "main")
    change(alex, deck_id, "d8", "main")
    alex.post(f"/decks/{deck_id}/runes", data={"back": "q=jinx"})
    assert ">12/12<" in alex.get(f"/decks/{deck_id}/edit").text
    exported = alex.get(f"/decks/{deck_id}/export.txt").text
    assert "10 Fury Rune" in exported and "2 Chaos Rune" in exported  # 80% of the power is Fury
    listing = alex.get("/decks").text
    assert "Jinx aggro" in listing and "Not Legal" in listing and "Private" in listing


def runes_of(client: TestClient, deck_id: int) -> str:
    return client.get(f"/decks/{deck_id}/export.txt").text.partition("Runes:\n")[2].strip()


def test_runes_start_evenly_split(alex: TestClient) -> None:
    imported = alex.post("/decks/import", data={"text": "1 Jinx, Loose Cannon\n3 Fury Brawler\n", "name": ""}, follow_redirects=False)
    deck_id = int(imported.headers["location"].split("/")[2])
    assert set(runes_of(alex, deck_id).splitlines()) == {"6 Fury Rune", "6 Chaos Rune"}  # the list had none

    change(alex, deck_id, "d10", "rune", "remove")
    change(alex, deck_id, "d19", "legend")  # Annie has the same domains: the player's own split stays
    assert set(runes_of(alex, deck_id).splitlines()) == {"5 Fury Rune", "6 Chaos Rune"}
    change(alex, deck_id, "d18", "legend")  # Vi (Body, Fury): the Chaos runes don't fit, so they start again
    assert runes_of(alex, deck_id) == "12 Fury Rune"  # the test catalog has no Body rune


def test_runes_are_not_missing_cards(alex: TestClient) -> None:
    deck_id = new_deck(alex)
    panel = alex.get(f"/decks/{deck_id}/edit").text
    assert "<b>0/1</b>" in panel  # only the Legend: the 12 runes aren't looked for
    assert "Own 0/6" not in panel


def test_the_builder_sorts_by_set_first(alex: TestClient) -> None:
    deck_id = new_deck(alex)
    assert '<option value="set" selected>' in alex.get(f"/decks/{deck_id}/edit").text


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


def test_a_bad_line_doesnt_stop_the_import_and_can_be_fixed(alex: TestClient) -> None:
    text = "1 Jinx, Loose Cannon\n3 Fury Brawlr\n2 Chaos Trick\n1 Nothing Like It\n"
    response = alex.post("/decks/import", data={"text": text, "name": "Half"}, follow_redirects=False)
    assert response.status_code == 303
    deck_id = int(response.headers["location"].split("/")[2])
    builder = alex.get(f"/decks/{deck_id}/edit").text
    assert "2 lines from the import couldn't be read" in builder
    assert 'value="3 Fury Brawlr"' in builder and "Did you mean Fury Brawler?" in builder

    # Fix the first, leave the second wrong: the fixed card is added, the other stays to fix.
    fixed = alex.post(f"/decks/{deck_id}/fix", data={"action": "fix", "line-0": "3 Fury Brawler", "line-1": "1 Nothing"},
                      follow_redirects=False)
    assert fixed.headers["location"] == f"/decks/{deck_id}/edit?fixed=3"
    builder = alex.get(fixed.headers["location"]).text
    assert "Added 3 cards from the fixed lines." in builder and "1 line from the import couldn't be read" in builder
    assert "3×</span> Fury Brawler" in alex.get(f"/decks/{deck_id}").text

    alex.post(f"/decks/{deck_id}/fix", data={"action": "drop"})
    assert "from the import couldn" not in alex.get(f"/decks/{deck_id}/edit").text


def test_click_adds_and_the_menu_has_playset_side_and_champion(alex: TestClient) -> None:
    deck_id = new_deck(alex)
    builder = alex.get(f"/decks/{deck_id}/edit?q=jinx").text
    assert "+ Add" not in builder and ">Side<" not in builder and "Search card text too" not in builder
    assert "Add a playset (3)" in builder and "Make Chosen Champion" in builder
    rebel = builder[builder.index('data-card="d2"'):][:400]
    assert 'data-champion="1"' in rebel and 'data-side="1"' in rebel  # Jinx - Rebel can be the champion
    assert '<input type="hidden" name="section" value="main">' in builder[builder.index('data-card="d2"'):][:800]

    panel = change(alex, deck_id, "d7", "main", "playset", panel=True)
    assert "3×</span> Fury Brawler" in panel
    again = alex.post(f"/decks/{deck_id}/cards", data={"card_id": "d7", "section": "main", "change": "playset"})
    assert again.status_code == 400 and "You already have 3 copies of Fury Brawler." in again.text


def test_a_card_in_the_deck_has_plus_and_minus_under_its_picture(alex: TestClient) -> None:
    deck_id = new_deck(alex)

    def stepper(card_id: str) -> str:
        page = alex.get(f"/decks/{deck_id}/edit").text
        tile = page[page.index(f'data-card="{card_id}" data-name'):]
        return tile[tile.index('<div class="stepper'):tile.index("</form>")]

    assert "hidden>" in stepper("d7")  # not in the deck yet
    panel = change(alex, deck_id, "d7", "main", "playset", panel=True)
    assert 'data-card="d7" data-section="main" data-copies="3"' in panel  # what the script reads
    assert "hidden>" not in stepper("d7") and "<output>3</output>" in stepper("d7")


def sections_of(client: TestClient, deck_id: int) -> dict[str, int]:
    """{section: copies} of Jinx - Rebel (d2) in the deck panel."""
    page = client.get(f"/decks/{deck_id}/edit").text
    return {s: int(n) for s, n in re.findall(r'data-card="d2" data-section="(\w+)" data-copies="(\d+)"', page)}


def test_the_chosen_champion_counts_as_a_copy(alex: TestClient) -> None:
    deck_id = new_deck(alex)

    def under_the_picture() -> str:
        page = alex.get(f"/decks/{deck_id}/edit").text
        tile = page[page.index('data-card="d2" data-name'):]
        return tile[tile.index('<div class="stepper'):tile.index("</form>")]

    change(alex, deck_id, "d2", "champion")
    assert "hidden>" not in under_the_picture() and "<output>1</output>" in under_the_picture()
    change(alex, deck_id, "d2", "main", "playset")  # up to 3 with the champion
    assert sections_of(alex, deck_id) == {"champion": 1, "main": 2} and "<output>3</output>" in under_the_picture()
    for card_id, section in (("d2", "main"), ("d2", "sideboard"), ("d3", "main")):  # d3: the Metal printing
        refused = alex.post(f"/decks/{deck_id}/cards", data={"card_id": card_id, "section": section, "change": "add"})
        assert refused.status_code == 400 and "You already have 3 copies of Jinx - Rebel." in refused.text

    for left in ({"champion": 1, "main": 1}, {"champion": 1}, {}):  # − takes the champion last
        change(alex, deck_id, "d2", "main", "remove")
        assert sections_of(alex, deck_id) == left
    assert "hidden>" in under_the_picture()


def test_making_one_of_three_copies_the_champion_moves_it(alex: TestClient) -> None:
    deck_id = new_deck(alex)
    change(alex, deck_id, "d2", "main", "playset")
    change(alex, deck_id, "d2", "champion")
    assert sections_of(alex, deck_id) == {"champion": 1, "main": 2}
    change(alex, deck_id, "d2", "champion")  # again: nothing more to move
    assert sections_of(alex, deck_id) == {"champion": 1, "main": 2}


def test_battlefields_have_their_own_tab_and_runes_only_the_panel(alex: TestClient) -> None:
    deck_id = new_deck(alex)
    battlefields, runes = {"d13", "d14", "d15", "d16"}, {"d10", "d11", "d12"}
    assert not shown(alex, deck_id, "all=1") & (battlefields | runes)
    assert shown(alex, deck_id, "tab=battlefields") == battlefields
    assert shown(alex, deck_id, "tab=battlefields&q=two") == {"d14"}
    assert shown(alex, deck_id, "tab=battlefields&energy_min=5&tag=Zaun&type=Unit") == battlefields  # no filters here
    tab = alex.get(f"/decks/{deck_id}/edit?tab=battlefields").text
    assert 'class="filter-panel"' not in tab and 'name="sort"' not in tab and 'name="q"' in tab

    for _ in range(6):
        change(alex, deck_id, "d10", "rune", "remove")
    panel = change(alex, deck_id, "d8", "main", panel=True)
    assert 'data-card="d10" data-section="rune" data-copies="0"' in panel  # still there, to add again
    assert 'data-card="d10"' not in alex.get(f"/decks/{deck_id}").text  # not on the deck's own page


def test_the_chosen_champion_is_picked_after_the_legend(alex: TestClient, sam: TestClient) -> None:
    deck_id = new_deck(alex)
    step = alex.get(f"/decks/{deck_id}/champion").text
    assert re.findall(r'name="card_id" value="(\w+)"', step) == ["d2", "d4"]  # Jinx's two; not the Metal one, not Vi
    chosen = alex.post(f"/decks/{deck_id}/champion", data={"card_id": "d4"}, follow_redirects=False)
    assert chosen.headers["location"] == f"/decks/{deck_id}/edit"
    assert 'data-card="d4" data-section="champion"' in alex.get(f"/decks/{deck_id}/edit").text
    assert sam.get(f"/decks/{deck_id}/champion").status_code == 404
    assert sam.post(f"/decks/{deck_id}/champion", data={"card_id": "d2"}).status_code == 404

    # Another Legend in the builder: its champions are asked for, unless the one chosen fits.
    assert f'data-move-on="/decks/{deck_id}/champion"' in change(alex, deck_id, "d18", "legend", panel=True)  # Vi
    assert "data-move-on" not in change(alex, deck_id, "d1", "legend", panel=True)  # Jinx again
    # A Legend without any Champion unit in the catalog (Annie): straight to the cards.
    assert "data-move-on" not in change(alex, deck_id, "d19", "legend", panel=True)
    assert alex.get(f"/decks/{deck_id}/champion", follow_redirects=False).headers["location"] == f"/decks/{deck_id}/edit"


def test_other_champions_signature_cards_are_hidden(alex: TestClient) -> None:
    deck_id = new_deck(alex)  # Jinx: Super Mega Death Rocket! (d6) is hers
    assert "d6" in shown(alex, deck_id, "")
    change(alex, deck_id, "d19", "legend")  # Annie has the same domains
    assert "d6" not in shown(alex, deck_id, "") | shown(alex, deck_id, "all=1")


def test_a_full_main_deck_moves_on_to_battlefields(alex: TestClient, con: sqlite3.Connection) -> None:
    deck_id = new_deck(alex)
    with con:  # 38 cards: quicker than 38 different test cards
        con.execute("INSERT INTO saved_deck_cards (deck_id, section, card_id, quantity) VALUES (?, 'main', 'd7', 38)", (deck_id,))
    assert "data-move-on" in change(alex, deck_id, "d8", "main", panel=True)
    assert "data-move-on" not in change(alex, deck_id, "d8", "main", panel=True)  # only when it fills up
    for _ in range(2):
        change(alex, deck_id, "d8", "main", "remove")
    plain = alex.post(f"/decks/{deck_id}/cards", data={"card_id": "d8", "section": "main", "change": "add"}, follow_redirects=False)
    assert plain.headers["location"] == f"/decks/{deck_id}/edit?tab=battlefields#card-tabs"
    for card_id in ("d13", "d14", "d15"):
        change(alex, deck_id, card_id, "battlefield")
    change(alex, deck_id, "d8", "main", "remove")
    assert "data-move-on" not in change(alex, deck_id, "d8", "main", panel=True)  # it has its battlefields


def test_the_search_pages_have_what_infinite_scroll_needs(alex: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from riftbound_card_db.web.routes import decks as deck_routes

    monkeypatch.setattr(deck_routes, "SEARCH_PAGE_SIZE", 3)
    deck_id = new_deck(alex)
    first = alex.get(f"/decks/{deck_id}/edit").text
    assert 'id="builder-grid"' in first and 'id="pager"' in first and 'rel="next"' in first
    assert "/static/infinite-scroll.js?v=" in first and "/static/infinite-scroll.js?v=" in alex.get("/cards").text
    assert not shown(alex, deck_id, "page=1") & shown(alex, deck_id, "page=2")


def test_search_looks_in_card_text_too(alex: TestClient) -> None:
    deck_id = new_deck(alex)
    # Every test card's rules text is "Hi"; no card name has it.
    assert "No cards match" not in alex.get(f"/decks/{deck_id}/edit?q=Hi").text


def test_a_neeko_deck_takes_3_extra_legends(alex: TestClient) -> None:
    deck_id = new_deck(alex)
    assert "Extra Legends (Neeko)" not in alex.get(f"/decks/{deck_id}/edit").text  # no Neeko, no section
    panel = change(alex, deck_id, "d17", "main", panel=True)
    assert "Extra Legends (Neeko)" in panel
    assert re.search(r"Extra Legends \(Neeko\) <span class=\"counter off\">0/3<", panel)
    assert 'data-extra-legend="1"' in alex.get(f"/decks/{deck_id}/edit?type=Legend").text
    for legend in ("d18", "d19", "d20"):
        panel = change(alex, deck_id, legend, "extra_legend", panel=True)
    assert '<span class="counter">3/3<' in panel
    twice = alex.post(f"/decks/{deck_id}/cards", data={"card_id": "d18", "section": "extra_legend", "change": "add"})
    assert twice.status_code == 400 and "already one of the extra Legends" in twice.text
    assert "Extra Legends:\n1 Annie - Dark Child\n1 Teemo - Swift Scout\n1 Vi - Piltover Enforcer\n" in \
        alex.get(f"/decks/{deck_id}/export.txt").text


def test_a_neeko_list_without_headers_finds_her_legends(alex: TestClient) -> None:
    text = "1 Jinx, Loose Cannon\n1 Vi - Piltover Enforcer\n1 Annie - Dark Child\n1 Teemo - Swift Scout\n1 Neeko, Blending In\n"
    response = alex.post("/decks/import", data={"text": text, "name": "Neeko"}, follow_redirects=False)
    deck_id = int(response.headers["location"].split("/")[2])
    exported = alex.get(f"/decks/{deck_id}/export.txt").text
    assert exported.startswith("Legend:\n1 Jinx - Loose Cannon\n\nExtra Legends:\n")  # the first Legend starts


def test_the_import_box_opens_from_the_top_button(alex: TestClient) -> None:
    page = alex.get("/decks/new").text
    assert '<details class="panel import-box" id="import">' in page  # closed: the button opens it
    assert page.index("Import a deck") < page.index("Start from a Legend")  # the button is at the top
    assert '<details class="panel import-box" id="import" open>' in alex.get("/decks/new?import=1").text
    assert 'href="/decks/new?import=1#import"' in alex.get("/decks").text


def test_stylesheets_have_versioned_addresses(alex: TestClient) -> None:
    """A changed stylesheet gets a new address, so browsers can't keep an old copy (the builder's
    card menu once closed at once because a cached web.css lacked its styles)."""
    page = alex.get("/decks").text
    found = re.search(r'href="/static/web\.css\?v=(\d+)"', page)
    assert found and int(found.group(1)) > 0
    assert alex.get(f"/static/web.css?v={found.group(1)}").status_code == 200
