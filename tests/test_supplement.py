"""Cards for sets Riftcodex lacks, from RiftHunt (catalog/supplement.py), with a fake RiftHunt."""

import argparse
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from conftest import make_card, write_raw
from riftbound_card_db.catalog import supplement
from riftbound_card_db.catalog.build import build_db
from riftbound_card_db.catalog.checks import validate_raw
from riftbound_card_db.catalog.lookup import card_details
from riftbound_card_db.cli.catalog import cmd_fetch
from riftbound_card_db.errors import PipelineError
from riftbound_card_db.paths import DataPaths


def rifthunt_card(code: str, name: str, **changes: Any) -> dict[str, Any]:
    """A card as RiftHunt's bulk download gives it (fields as seen on 2026-11-28)."""
    card: dict[str, Any] = {
        "id": code, "riftboundId": code, "name": name, "cleanName": name, "num": 1,
        "energy": 2, "might": 1, "power": None, "type": "Unit", "supertype": None, "rarity": "Common",
        "domains": ["Fury"], "text": "Deal 1.", "rich": "<p>Deal 1.</p>", "flavour": None,
        "set": "RAD", "setName": "Radiance", "tags": ["Yordle"], "artist": "Someone", "tcgId": "722276",
        "imgUrl": "https://cmsassets.rgpub.io/sanity/images/x/abc-744x1039.png?accountingTag=RB",
        "orientation": "portrait", "alt": False, "over": False, "sig": False, "variant": "base",
    }
    card.update(changes)
    return card


def rifthunt(cards: list[dict[str, Any]]) -> dict[str, Any]:
    sets = [{"id": "RAD", "name": "Radiance", "count": len(cards), "released": "2026-10-23"},
            {"id": "TST", "name": "Test Set", "count": 99, "released": "2026-01-01"}]
    return {"fetched": "2026-11-19T00:00:00Z", "source": "riotgames.com", "sets": sets, "cards": cards}


RAD = [rifthunt_card("rad-001-167", "Amateur Demolitionist"),
       rifthunt_card("rad-r01", "Fury Rune", type="Rune", supertype="Basic", text=None, rich=None,
                     energy=None, might=None),
       rifthunt_card("rad-168*-167", "Ekko (Signature)", id="tcg:724638", num=168, sig=True, rarity="Showcase"),
       rifthunt_card("tst-001-003", "Already in Riftcodex", set="TST")]


def raw_with_supplement(tmp_path: Path, body: dict[str, Any]) -> Path:
    raw = write_raw(tmp_path / "raw" / "20261128T000000Z", [make_card(1)], total=1)
    supplement.save_supplement(raw, body)
    return raw


def test_cards_for_a_set_riftcodex_lacks_are_added_with_their_printed_code_as_id(tmp_path: Path) -> None:
    raw = raw_with_supplement(tmp_path, rifthunt(RAD))
    catalog = validate_raw(raw)
    ids = sorted(card.id for card in catalog.cards)
    # TST comes from Riftcodex only; RiftHunt's copy of it is ignored.
    assert ids == ["c1", "rad-001-167", "rad-168*-167", "rad-r01"]
    assert any("3 cards for RAD come from RiftHunt" in str(p) for p in catalog.warnings)
    build_db(catalog, tmp_path / "catalog.db")
    card = card_details(tmp_path / "catalog.db", ["rad-r01"])["rad-r01"]
    assert (card.name, card.set_id, card.type) == ("Fury Rune", "RAD", "Rune")


def test_nothing_is_taken_once_riftcodex_lists_the_set() -> None:
    cards, sets = supplement.extra_records(rifthunt(RAD), {"TST", "RAD"})
    assert (cards, sets) == ([], [])


def test_the_supplement_is_checksummed_like_the_other_raw_files(tmp_path: Path) -> None:
    raw = raw_with_supplement(tmp_path, rifthunt(RAD))
    (raw / supplement.SUPPLEMENT_FILE).write_text("{}", encoding="utf-8")
    with pytest.raises(PipelineError, match="checksum"):
        validate_raw(raw)


def test_a_bad_card_from_rifthunt_fails_validation_like_any_other(tmp_path: Path) -> None:
    raw = raw_with_supplement(tmp_path, rifthunt([rifthunt_card("rad-002-167", "Odd", rarity="Mythic")]))
    with pytest.raises(PipelineError):
        validate_raw(raw)


def fake_rifthunt(handler: Any) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_fetch_supplement_refuses_errors_and_other_shapes() -> None:
    ok = supplement.fetch_supplement(fake_rifthunt(lambda r: httpx.Response(200, json=rifthunt(RAD))))
    assert len(ok["cards"]) == 4
    with pytest.raises(PipelineError, match="HTTP 403"):
        supplement.fetch_supplement(fake_rifthunt(lambda r: httpx.Response(403, text="no")))
    with pytest.raises(PipelineError, match="no 'cards'"):
        supplement.fetch_supplement(fake_rifthunt(lambda r: httpx.Response(200, json={"data": []})))


def test_fetch_with_keep_riftcodex_copies_the_last_download(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paths = DataPaths(tmp_path)
    base = write_raw(paths.raw / "20261028T000000Z", [make_card(1)], total=1)
    monkeypatch.setattr(supplement, "make_supplement_client",
                        lambda: fake_rifthunt(lambda r: httpx.Response(200, json=rifthunt(RAD))))
    raw = cmd_fetch(argparse.Namespace(keep_riftcodex=True), paths)
    assert raw != base
    assert (raw / "cards.json").read_bytes() == (base / "cards.json").read_bytes()
    manifest = json.loads((raw / "manifest.json").read_text())
    assert manifest["copied_from"] == base.name and supplement.SUPPLEMENT_FILE in manifest["files"]
    assert len(validate_raw(raw).cards) == 4
