"""Deck codes (Piltover Archive's format), deck links, Tabletop Simulator lists, and the one
import box that tells them apart. No network: links use a fake page."""

import sqlite3
from pathlib import Path

import pytest

from riftbound_card_db.catalog.match import CardMatcher
from riftbound_card_db.decks import code as deck_codes
from riftbound_card_db.decks.cards import load_deck_catalog
from riftbound_card_db.decks.code import (
    base32_encode,
    code_for,
    decode,
    deck_code,
    deck_from_code,
    encode,
    looks_like_code,
    varint,
)
from riftbound_card_db.decks.importing import CODE, LINK, LIST, read_deck
from riftbound_card_db.decks.links import code_from_link
from riftbound_card_db.decks.text import import_text
from riftbound_card_db.errors import PipelineError

# A real public deck on Piltover Archive (decks/view/4884f2cd-…, read 2026-12-01): Legend Annie,
# Dark Child (OGS-017), Chosen Champion Annie, Stubborn (OGS-010), 40 main-deck cards with the
# champion, 3 battlefields, 7 Fury + 5 Chaos runes, an 8-card sideboard. Version 3.
PILTOVER_DECK = ("CMAAAAAAAAAQCAAAA4AACAIAACTACAABBMAAABAYDMSCPKABVUA3AANWAG3QDOIBAIAQAAANAEAQACYCAUAAAHNJAGRAFJ"
                 "ACVIBAEAIABIIQAAIDAAAKSANMAG2ACAICAAAB2IYBAEAAU")
# The library README's example (version 2): its encode input is the deck below.
README_DECK = ("CIAAAAAAAAAQCAAAA4AACAIAABMQAAILAAAAICIMDMOVOX3AM5UHIAIDAAACO6XYAEAQKAAABX3QDGACUABKIAQAAEBQAAAWDBO"
               "QCAQAABMHE")


def test_a_real_piltover_archive_code() -> None:
    deck = decode(PILTOVER_DECK)
    assert deck.version == 3 and deck.champion == "OGS-010"
    assert sum(deck.main.values()) == 1 + 40 + 3 + 12  # Legend, main deck with the champion, battlefields, runes
    assert deck.main["OGS-017"] == 1 and deck.main["OGS-010"] == 1  # the champion is counted in the main deck
    assert (deck.main["OGN-007"], deck.main["OGN-166"]) == (7, 5)
    assert deck.sideboard == {"OGN-169": 2, "OGN-029": 1, "OGN-172": 2, "OGN-180": 2, "OGN-035": 1}
    assert encode(deck.main, deck.sideboard, deck.champion) == PILTOVER_DECK  # byte for byte like the library


def test_the_libraries_readme_example() -> None:
    deck = decode(README_DECK)
    threes = ["004", "009", "012", "027", "029", "087", "095", "096", "103", "104", "116"]
    assert deck.main == {"OGN-007": 7, "OGN-089": 5, **{f"OGN-{n}": 3 for n in threes},
                         "OGN-039": 2, "OGN-122": 2, "OGN-248": 2,
                         **{f"OGN-{n}": 1 for n in ["013", "247", "280", "288", "292"]}}
    assert deck.sideboard == {"OGN-022": 2, "OGN-024": 2, "OGN-093": 2, "OGN-088": 1, "OGN-114": 1}
    assert deck.version == 2 and deck.champion is None


def test_runes_specials_signed_and_big_counts_round_trip() -> None:
    runes = {"VEN-R01": 6, "VEN-R02a": 6, "OGN-007": 3, "OGN-299*": 1}
    coded = decode(encode(runes, {"SFD-012": 2}, "OGN-299*"))
    assert coded.version == 4 and coded.champion == "OGN-299*"  # signed: "*" like our catalog (the library says "s")
    assert coded.main == runes and coded.sideboard == {"SFD-012": 2}
    specials = decode(encode({"VEN-SP1": 1, "UNL-100": 20}, {}, None))  # "any number of Spiderling"
    assert specials.version == 5 and specials.main == {"VEN-SP1": 1, "UNL-100": 20}
    assert decode(encode({"UNL-100": 20}, {}, None)).version == 5  # high count only: no flag bytes


@pytest.mark.parametrize(("code", "message"), [
    (PILTOVER_DECK[:3], "cut off"),  # only the first byte
    (base32_encode(bytes([0x17, 0])), "version 7"),
    (base32_encode(bytes([0x13, *varint(0) * 11, 1, 1, 9, 0, 5])), "set this app doesn't know"),  # its only card
    (base32_encode(bytes([0x13, *[0] * 16])), "no cards"),
])
def test_codes_with_nothing_readable_fail_loudly(code: str, message: str) -> None:
    with pytest.raises(PipelineError, match=message):
        decode(code)


def test_a_damaged_code_keeps_the_cards_before_the_damage() -> None:
    whole = decode(PILTOVER_DECK)
    cut = decode(PILTOVER_DECK[:60])
    assert cut.damage is not None and "cut off" in cut.damage
    assert 0 < cut.card_count() < whole.card_count()
    assert all(whole.main[card] == copies for card, copies in cut.main.items())  # what was read is right
    typo = decode(PILTOVER_DECK[:70] + "1" + PILTOVER_DECK[71:])
    assert typo.damage is not None and typo.damage.startswith("Letter 71 of the code (“1”)")
    assert cut.card_count() <= typo.card_count() < whole.card_count()


def test_neeko_extra_legends_are_version_6() -> None:
    coded = decode(base32_encode(bytes([0x16, 0, 1, 1, 1, 1, 0, 0, 7, 0, 0, 1, 0, 0, 3])))
    assert coded.version == 6 and coded.main == {"OGN-007": 1} and coded.legends == ["OGN-003"]
    again = decode(encode({"OGN-007": 1}, {}, None, ["OGN-003", "SFD-010", "VEN-R01"]))
    assert again.version == 6 and again.legends == ["OGN-003", "SFD-010", "VEN-R01"]  # order kept


def test_what_looks_like_a_code() -> None:
    assert looks_like_code(PILTOVER_DECK) and looks_like_code(PILTOVER_DECK[:50] + "\n" + PILTOVER_DECK[50:])
    assert not looks_like_code("Scrapheap")
    assert not looks_like_code("CLEAVERS AND CLEAVERS AND MORE")  # starts like a code, but has spaces
    assert not looks_like_code(PILTOVER_DECK.lower())  # codes are upper case; a lower-case word is a name
    assert not looks_like_code("3 Jinx - Rebel")


def test_our_card_ids_as_codes() -> None:
    assert code_for("ven-084a-166") == "VEN-084a"
    assert code_for("ogn-299*-298") == "OGN-299*"
    assert code_for("ven-r01-166") == "VEN-R01" and code_for("rad-sp1-005") == "RAD-SP1"
    assert code_for("opp-001-024") is None  # promo sets can't be in a code
    assert code_for("sfd-t03") is None


# --- With a catalog (the deck test cards are set TST, which we add to the code's set table) ------


@pytest.fixture
def catalog_db(tmp_path: Path, deck_catalog_db: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setitem(deck_codes.SET_NUMBERS, "TST", 9)
    return deck_catalog_db


DECK = {"legend": {"d1": 1}, "champion": {"d2": 1}, "main": {"d2": 2, "d7": 3}, "rune": {"d10": 6, "d11": 6},
        "battlefield": {"d13": 1, "d14": 1, "d15": 1}, "sideboard": {"d8": 2}}


def test_a_deck_survives_code_and_back(catalog_db: Path) -> None:
    catalog = load_deck_catalog(catalog_db)
    code = deck_code(DECK, catalog)
    assert decode(code).main["TST-002"] == 3  # 2 in the main deck + the Chosen Champion, like Piltover Archive
    read = deck_from_code(code, CardMatcher(catalog_db), catalog)
    assert read.cards == DECK and read.problems == []


def test_a_neeko_deck_survives_code_and_back(catalog_db: Path) -> None:
    catalog = load_deck_catalog(catalog_db)
    neeko = {**DECK, "main": {"d17": 1, "d7": 3}, "extra_legend": {"d18": 1, "d19": 1, "d20": 1}}
    code = deck_code(neeko, catalog)
    assert decode(code).version == 6 and "TST-018" not in decode(code).main  # extra Legends in their own block
    assert deck_from_code(code, CardMatcher(catalog_db), catalog).cards == neeko


def test_cards_we_dont_have_come_back_as_lines_to_fix(catalog_db: Path) -> None:
    catalog = load_deck_catalog(catalog_db)
    code = encode({"TST-001": 1, "OGN-500": 3, "OGN-501": 1}, {"OGN-502": 2}, None)
    read = deck_from_code(code, CardMatcher(catalog_db), catalog)
    assert read.cards == {"legend": {"d1": 1}}
    assert [(p.section, p.line) for p in read.problems] == [(None, "3 OGN-500"), (None, "1 OGN-501"), ("sideboard", "2 OGN-502")]
    assert "isn't in our card list" in read.problems[0].message
    with pytest.raises(PipelineError, match="None of the deck code's cards"):
        deck_from_code(encode({"OGN-500": 3}, {}, None), CardMatcher(catalog_db), catalog)


def test_a_cut_off_code_imports_what_it_can_and_says_so(catalog_db: Path) -> None:
    catalog = load_deck_catalog(catalog_db)
    code = deck_code(DECK, catalog)
    read = deck_from_code(code[:-6], CardMatcher(catalog_db), catalog)
    assert read.cards and read.cards != DECK
    assert read.problems[-1].line == "" and "cut off" in read.problems[-1].message


def test_a_promo_printing_is_written_as_another_printing(catalog_db: Path) -> None:
    con = sqlite3.connect(catalog_db)
    with con:
        con.execute("UPDATE cards SET riftbound_id = 'opp-003-024' WHERE id = 'd3'")  # the Metal Jinx, a promo now
    con.close()
    catalog = load_deck_catalog(catalog_db)
    assert decode(deck_code({"champion": {"d3": 1}}, catalog)).champion == "TST-002"  # same name, codable
    con = sqlite3.connect(catalog_db)
    with con:
        con.execute("UPDATE cards SET riftbound_id = 'opp-002-024' WHERE id = 'd2'")
    con.close()
    with pytest.raises(PipelineError, match="Jinx - Rebel can't be written in a deck code"):
        deck_code({"champion": {"d3": 1}}, load_deck_catalog(catalog_db))


def test_tabletop_simulator_lines(catalog_db: Path) -> None:
    deck = import_text("TST-001-1 TST-002-1 TST-007-1 TST-007-1 TST-010-1\n", CardMatcher(catalog_db),
                       load_deck_catalog(catalog_db)).cards
    assert deck == {"legend": {"d1": 1}, "champion": {"d2": 1}, "main": {"d7": 2}, "rune": {"d10": 1}}


# --- Links -----------------------------------------------------------------------------------------


def page_with(code: str) -> str:
    return f'<a class="btn" href="/deckbuilder?code={code}">Build</a><a href="/decks">Decks</a>'


def test_piltover_archive_links() -> None:
    asked: list[str] = []

    def fetch(url: str) -> str:
        asked.append(url)
        return page_with(PILTOVER_DECK)

    view = "https://www.piltoverarchive.com/decks/view/4884F2CD-e47e-41cf-b705-7df1417259a2?ref=x"
    assert code_from_link(view, fetch) == PILTOVER_DECK
    assert asked == ["https://piltoverarchive.com/decks/view/4884f2cd-e47e-41cf-b705-7df1417259a2"]  # our own address
    assert code_from_link(f"piltoverarchive.com/deckbuilder?code={PILTOVER_DECK}", fetch) == PILTOVER_DECK
    assert len(asked) == 1  # a builder link holds the code: nothing downloaded


@pytest.mark.parametrize(("link", "message"), [
    ("https://riftbound.gg/decks/some-deck", "from Riftbound.gg"),
    ("https://evil.example/piltoverarchive.com/decks/view/4884f2cd-e47e-41cf-b705-7df1417259a2", "from evil.example"),
    ("https://piltoverarchive.com.evil.example/decks/view/4884f2cd-e47e-41cf-b705-7df1417259a2", "from piltoverarchive.com.evil"),
    ("https://piltoverarchive.com/cards", "isn't a deck"),
    ("https://piltoverarchive.com/decks/view/4884f2cd-e47e-41cf-b705-7df1417259a2", "Couldn't find the deck code"),
])
def test_links_we_cant_read_say_what_to_do(link: str, message: str) -> None:
    with pytest.raises(PipelineError, match=message) as error:
        code_from_link(link, lambda url: "<html>no code here</html>")
    assert "copy" in error.value.fix


def test_one_box_reads_codes_links_and_lists(catalog_db: Path) -> None:
    catalog = load_deck_catalog(catalog_db)
    matcher = CardMatcher(catalog_db)
    code = deck_code(DECK, catalog)
    assert read_deck(code, matcher, catalog).source == CODE
    link = "https://piltoverarchive.com/decks/view/4884f2cd-e47e-41cf-b705-7df1417259a2"
    linked = read_deck(f"  {link}\n", matcher, catalog, fetch=lambda url: page_with(code))
    assert linked.source == LINK and linked.cards == DECK
    assert read_deck("1 Jinx - Loose Cannon\n3 Fury Brawler\n", matcher, catalog).source == LIST
