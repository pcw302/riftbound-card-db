"""The constructed deck rules (decks/rules.py) and the ban list (decks/banned.py).

Each test starts from one legal deck and breaks exactly one rule, so each rule is shown to
give its own problem and nothing else."""

import json
from pathlib import Path

import pytest

from riftbound_card_db.decks import banned
from riftbound_card_db.decks.rules import DeckCard, champion_part, check_deck, default_section, fits_domains
from riftbound_card_db.errors import PipelineError

LEGEND = DeckCard("leg", "Jinx - Loose Cannon", "Legend", "Champion", ("Chaos", "Fury"), ("Jinx",))
CHAMPION = DeckCard("champ", "Jinx - Rebel", "Unit", "Champion", ("Fury",), ("Jinx", "Zaun"), 4)
OTHER_JINX = DeckCard("champ2", "Jinx, Demolitionist", "Unit", "Champion", ("Chaos",), ("Jinx",), 3)
VI = DeckCard("vi", "Vi - Enforcer", "Unit", "Champion", ("Fury",), ("Vi",), 3)
SIGNATURE = DeckCard("sig", "Super Mega Death Rocket!", "Spell", "Signature", ("Chaos", "Fury"), ("Jinx",), 5)
OTHER_SIGNATURE = DeckCard("sig2", "Hextech Gauntlets", "Gear", "Signature", ("Fury", "Order"), ("Vi",), 2)
CALM_UNIT = DeckCard("calm", "Calm Monk", "Unit", None, ("Calm",), (), 2)
TWO_DOMAIN = DeckCard("fury-calm", "Fury Calm Thing", "Spell", None, ("Calm", "Fury"), (), 2)
FURY_RUNE = DeckCard("fr", "Fury Rune", "Rune", "Basic", ("Fury",), ())
CHAOS_RUNE = DeckCard("cr", "Chaos Rune", "Rune", "Basic", ("Chaos",), ())
CALM_RUNE = DeckCard("calmr", "Calm Rune", "Rune", "Basic", ("Calm",), ())
BANNED_CARD = DeckCard("ban", "Scrapheap", "Gear", None, ("Chaos",), (), 1)
# 13 different ordinary cards, 3 copies each: 39 + the Chosen Champion = 40.
FILLER = [DeckCard(f"f{n}", f"Filler {n}", "Unit" if n % 2 else "Spell", None, ("Fury",) if n % 3 else ("Chaos",), (), n % 6)
          for n in range(13)]
BATTLEFIELDS = [DeckCard(f"b{n}", f"Battlefield {n}", "Battlefield", None, ("Colorless",), ()) for n in range(4)]
NEEKO = DeckCard("neeko", "Neeko, Blending In", "Unit", "Champion", ("Colorless",), ("Neeko",), 3)
# Legends for Neeko to bring: from any domains (they're outside the deck's Domain Identity).
OTHER_LEGENDS = [DeckCard(f"leg{n}", f"Other Legend {n}", "Legend", "Champion", ("Calm", "Mind"), ()) for n in range(4)]

ALL = [LEGEND, CHAMPION, OTHER_JINX, VI, SIGNATURE, OTHER_SIGNATURE, CALM_UNIT, TWO_DOMAIN, FURY_RUNE, CHAOS_RUNE,
       CALM_RUNE, BANNED_CARD, *FILLER, *BATTLEFIELDS, NEEKO, *OTHER_LEGENDS]
CARDS = {card.id: card for card in ALL}
CHAMPIONS = frozenset({"jinx", "vi"})
BANNED = frozenset({"scrapheap"})


def legal_deck() -> dict[str, dict[str, int]]:
    return {
        "legend": {"leg": 1},
        "champion": {"champ": 1},
        "main": {card.id: 3 for card in FILLER},
        "battlefield": {"b0": 1, "b1": 1, "b2": 1},
        "rune": {"fr": 6, "cr": 6},
        "sideboard": {},
    }


def messages(deck: dict[str, dict[str, int]]) -> list[str]:
    return [p.message for p in check_deck(deck, CARDS, CHAMPIONS, BANNED)]


def test_legal_deck_has_no_problems() -> None:
    assert messages(legal_deck()) == []


def test_needs_a_legend() -> None:
    deck = legal_deck()
    deck["legend"] = {}
    assert messages(deck) == ["Choose a Legend."]


def test_champion_must_share_the_legends_tag() -> None:
    deck = legal_deck()
    deck["champion"] = {"vi": 1}
    assert messages(deck) == ["Vi - Enforcer doesn't share the Legend's champion tag; choose a Jinx champion."]


def test_either_champion_of_the_legend_works() -> None:
    deck = legal_deck()
    deck["champion"] = {"champ2": 1}  # a different Jinx: matched by tag, not name (CR 103.2.a.2)
    assert messages(deck) == []


def test_a_signature_unit_cant_be_the_champion() -> None:
    tibbers = DeckCard("tib", "Tibbers", "Unit", "Signature", ("Fury",), ("Jinx",), 6)
    deck = legal_deck()
    deck["champion"] = {"tib": 1}
    problems = [p.message for p in check_deck(deck, {**CARDS, "tib": tibbers}, CHAMPIONS, BANNED)]
    assert problems == ["Tibbers is not a Champion unit, so it can't be the Chosen Champion."]


def test_main_deck_must_be_exactly_40() -> None:
    deck = legal_deck()
    deck["main"]["f0"] = 2
    assert messages(deck) == ["The main deck has 39 of 40 cards (with the Chosen Champion); add 1."]
    deck["main"]["f0"] = 3
    deck["main"]["sig"] = 1  # one too many
    assert messages(deck) == ["The main deck has 41 cards (with the Chosen Champion); remove 1 to get to 40."]


def test_at_most_three_copies_of_a_name_counting_champion_and_sideboard() -> None:
    deck = legal_deck()
    deck["main"]["f0"] = 2
    deck["main"]["champ"] = 1  # the champion is already in once: 2 copies is fine, 40 cards
    assert messages(deck) == []
    deck["sideboard"] = {"champ": 2}  # now 4 Jinx - Rebel over champion, main and sideboard
    assert messages(deck) == ["4 copies of Jinx - Rebel; at most 3 are allowed (main deck, Chosen Champion and sideboard together)."]


def test_at_most_three_signature_cards_of_the_legends_champion() -> None:
    deck = legal_deck()
    del deck["main"]["f0"]
    deck["main"]["sig"] = 3
    assert messages(deck) == []
    deck["sideboard"] = {"sig": 1}
    assert "4 copies of Super Mega Death Rocket!; at most 3 are allowed (main deck, Chosen Champion and sideboard together)." in messages(deck)
    assert "4 Signature cards; at most 3 are allowed in total." in messages(deck)


def test_another_champions_signature_is_refused() -> None:
    deck = legal_deck()
    deck["sideboard"] = {"sig2": 1}
    assert "Hextech Gauntlets is another champion's Signature card; only your Legend's are allowed." in messages(deck)


def test_domain_identity_needs_every_domain_of_a_card() -> None:
    deck = legal_deck()
    deck["sideboard"] = {"fury-calm": 1, "calm": 1}
    assert messages(deck) == [
        "Calm Monk is outside your Legend's domains (Chaos and Fury).",
        "Fury Calm Thing is outside your Legend's domains (Chaos and Fury).",
    ]


def test_runes_must_be_12_of_the_legends_domains() -> None:
    deck = legal_deck()
    deck["rune"] = {"fr": 6, "calmr": 5}
    assert messages(deck) == ["Calm Rune is outside your Legend's domains (Chaos and Fury).",
                              "11 runes; the rune deck needs exactly 12."]


def test_three_different_battlefields() -> None:
    deck = legal_deck()
    deck["battlefield"] = {"b0": 2, "b1": 1}
    assert messages(deck) == ["Battlefield 0 is in more than once; each battlefield must have a different name."]
    deck["battlefield"] = {"b0": 1, "b1": 1, "b2": 1, "b3": 1}
    assert messages(deck) == ["4 battlefields; choose exactly 3."]


def test_sideboard_at_most_ten() -> None:
    deck = legal_deck()
    deck["sideboard"] = {"champ2": 3, "sig": 3}
    assert messages(deck) == []
    many = {f"x{n}": 1 for n in range(11)}
    extra = {f"x{n}": DeckCard(f"x{n}", f"Extra {n}", "Spell", None, ("Fury",), ()) for n in range(11)}
    deck["sideboard"] = many
    problems = [p.message for p in check_deck(deck, {**CARDS, **extra}, CHAMPIONS, BANNED)]
    assert problems == ["The sideboard has 11 cards; at most 10 are allowed."]


def test_banned_cards_are_named() -> None:
    deck = legal_deck()
    deck["sideboard"] = {"ban": 1}
    assert messages(deck) == ["Scrapheap is banned; replace it."]


def test_card_in_the_wrong_section() -> None:
    deck = legal_deck()
    deck["main"]["f0"] = 2
    deck["main"]["fr"] = 1  # a rune in the main deck
    assert messages(deck) == ["Fury Rune is a Rune and can't be in the main deck."]


def test_card_removed_from_the_catalog() -> None:
    deck = legal_deck()
    deck["sideboard"] = {"gone": 1}
    assert messages(deck) == ["A card (gone) is no longer in the card catalog; remove it."]


def test_helpers() -> None:
    assert champion_part("Jinx - Rebel") == champion_part("Jinx, Demolitionist") == "jinx"
    assert fits_domains(BATTLEFIELDS[0], frozenset({"Fury"}))
    assert not fits_domains(TWO_DOMAIN, frozenset({"Fury"}))
    assert [default_section(c) for c in (LEGEND, FURY_RUNE, BATTLEFIELDS[0], SIGNATURE)] == ["legend", "rune", "battlefield", "main"]


# --- The ban list ---------------------------------------------------------------------------


def test_committed_ban_list_reads() -> None:
    ban_list = banned.load_banned()
    assert len(ban_list.bans) == 22
    assert "dravenvanquisher" in ban_list.names
    assert ban_list.since("Draven - Vanquisher") == "2026-03-31"  # the catalog's spelling matches too
    assert ban_list.since("Jinx - Rebel") is None


def write_bans(tmp_path: Path, bans: object) -> Path:
    path = tmp_path / "banned.json"
    path.write_text(json.dumps({"format": "x", "updated": "2026-01-01", "source": "s", "banned": bans}))
    return path


@pytest.mark.parametrize("bans, wanted", [
    ("Scrapheap", "should be a list"),
    ([{"since": "2026-01-01"}], "ban 1 has no card name"),
    ([{"name": "Scrapheap", "since": "March"}], "needs a \"since\" date"),
])
def test_bad_ban_list_is_refused(tmp_path: Path, bans: object, wanted: str) -> None:
    with pytest.raises(PipelineError, match=wanted):
        banned.load_banned(write_bans(tmp_path, bans))


def test_misspelt_ban_is_found(tmp_path: Path) -> None:
    ban_list = banned.load_banned(write_bans(tmp_path, [{"name": "Scrapheap", "since": "2026-01-01"},
                                                        {"name": "Scrap Heep", "since": "2026-01-01"}]))
    assert banned.unknown_names(ban_list, ["Scrapheap", "Jinx - Rebel"]) == ["Scrap Heep"]
    with pytest.raises(PipelineError, match="Scrap Heep"):
        banned.check_names(ban_list, ["Scrapheap"])


# --- Neeko: "choose 3 different legends in addition to your starting legend" ---------------------


def neeko_deck(where: str = "main") -> dict[str, dict[str, int]]:
    deck = legal_deck()
    deck["main"] = {**deck["main"], "f0": 2}  # make room for Neeko: still 40
    deck[where] = {**deck.get(where, {}), "neeko": 1}
    deck["extra_legend"] = {"leg0": 1, "leg1": 1, "leg2": 1}
    return deck


def test_a_neeko_deck_with_3_different_extra_legends_is_legal() -> None:
    assert messages(neeko_deck()) == []


def test_neeko_in_the_sideboard_also_needs_extra_legends() -> None:
    deck = neeko_deck("sideboard")
    deck["main"]["f0"] = 3
    deck["extra_legend"] = {"leg0": 1}
    assert messages(deck) == ["With Neeko, Blending In in the deck, choose 3 extra Legends (1 so far); choose 2 more."]


def test_neeko_needs_exactly_3() -> None:
    deck = neeko_deck()
    deck["extra_legend"] = {"leg0": 1, "leg1": 1, "leg2": 1, "leg3": 1}
    assert messages(deck) == ["With Neeko, Blending In in the deck, choose 3 extra Legends (4 so far); remove 1."]


def test_extra_legends_must_have_different_names() -> None:
    deck = neeko_deck()
    deck["extra_legend"] = {"leg0": 2, "leg1": 1}
    assert messages(deck) == ["Other Legend 0 is an extra Legend more than once; each must have a different name."]
    deck["extra_legend"] = {"leg0": 1, "leg1": 1, "leg": 1}  # the starting Legend again
    assert messages(deck) == ["Jinx - Loose Cannon is already your starting Legend; choose a different extra Legend."]


def test_extra_legends_without_neeko_are_refused() -> None:
    deck = legal_deck()
    deck["extra_legend"] = {"leg0": 1}
    assert messages(deck) == ["Only a deck with Neeko, Blending In can have extra Legends; remove them, or add Neeko."]
