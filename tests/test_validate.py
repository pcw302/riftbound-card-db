"""Validation of raw downloads: every problem is found, reported clearly, and blocks the build."""

import json
from pathlib import Path
from typing import Any

import pytest

from conftest import BASE_SET, make_card, write_raw
from riftbound_card_db.catalog.checks import ValidationFailed, validate_raw
from riftbound_card_db.errors import PipelineError
from riftbound_card_db.files import sha256_of


def test_valid_catalog_passes(valid_raw: Path) -> None:
    catalog = validate_raw(valid_raw)
    assert len(catalog.cards) == 3
    assert catalog.problems == []


def errors_for(tmp_path: Path, cards: list[dict[str, Any]], **kwargs: Any) -> str:
    """Write a raw folder, validate it, and return the error report (it must fail)."""
    raw = write_raw(tmp_path / "raw", cards, **kwargs)
    with pytest.raises(ValidationFailed) as exc:
        validate_raw(raw)
    return str(exc.value)


def test_missing_field(tmp_path: Path) -> None:
    card = make_card(1)
    del card["name"]
    msg = errors_for(tmp_path, [card, make_card(2), make_card(3)])
    assert "field 'name'" in msg
    assert "Field required" in msg


def test_wrong_type(tmp_path: Path) -> None:
    msg = errors_for(tmp_path, [make_card(1, collector_number="one"), make_card(2), make_card(3)])
    assert "field 'collector_number'" in msg


def test_unknown_rarity_says_which_list_to_extend(tmp_path: Path) -> None:
    msg = errors_for(tmp_path, [make_card(1, **{"classification.rarity": "Mythic"}), make_card(2), make_card(3)])
    assert "'Mythic'" in msg and "ALLOWED_RARITIES" in msg


def test_negative_stat(tmp_path: Path) -> None:
    msg = errors_for(tmp_path, [make_card(1, **{"attributes.might": -1}), make_card(2), make_card(3)])
    assert "can't be negative" in msg


def test_empty_domain(tmp_path: Path) -> None:
    msg = errors_for(tmp_path, [make_card(1, **{"classification.domain": []}), make_card(2), make_card(3)])
    assert "at least one domain" in msg


def test_all_errors_reported_at_once(tmp_path: Path) -> None:
    cards = [make_card(1, **{"classification.rarity": "X"}), make_card(2, orientation="sideways"), make_card(3)]
    msg = errors_for(tmp_path, cards)
    assert "2 error(s)" in msg
    assert "item 0" in msg
    assert "item 1" in msg


def test_duplicate_id(tmp_path: Path) -> None:
    msg = errors_for(tmp_path, [make_card(1), make_card(2, id="c1"), make_card(3)])
    assert "'c1' appears 2 times" in msg


def test_missing_page_detected(tmp_path: Path) -> None:
    msg = errors_for(tmp_path, [make_card(1), make_card(2), make_card(3)], total=103)
    assert "API reported a total of 103" in msg


def test_card_in_unknown_set(tmp_path: Path) -> None:
    msg = errors_for(tmp_path, [make_card(1), make_card(2), make_card(3, **{"set.set_id": "ZZZ"})])
    assert "'ZZZ', which is not in sets.json" in msg


def test_edited_raw_file_is_rejected(valid_raw: Path) -> None:
    path = valid_raw / "cards.json"
    path.write_text(path.read_text().replace("Test Unit", "Edited"), encoding="utf-8")
    with pytest.raises(PipelineError, match="checksum"):
        validate_raw(valid_raw)


def test_missing_manifest(valid_raw: Path) -> None:
    (valid_raw / "manifest.json").unlink()
    with pytest.raises(PipelineError, match="No manifest.json"):
        validate_raw(valid_raw)


def test_stale_duplicate_dropped_with_warning(tmp_path: Path) -> None:
    stale = make_card(9, riftbound_id="tst-001-003", tcgplayer_id=None)  # same code as card 1, no tcgplayer id
    raw = write_raw(tmp_path / "raw", [make_card(1), stale, make_card(2), make_card(3)])
    json_sets = json.loads((raw / "sets.json").read_text())
    assert json_sets["items"][0]["card_count"] == 3  # stale copy makes the set count look off by one
    catalog = validate_raw(raw)
    assert {c.id for c in catalog.cards} == {"c1", "c2", "c3"}
    assert any("dropped 1 stale duplicate" in w.message for w in catalog.warnings)


def test_separate_printings_with_same_code_are_kept(tmp_path: Path) -> None:
    metal = make_card(9, riftbound_id="tst-001-003", name="Test Unit (Metal)")  # has its own tcgplayer id
    catalog = validate_raw(write_raw(tmp_path / "raw", [make_card(1), metal, make_card(2), make_card(3)]))
    assert {c.id for c in catalog.cards} == {"c1", "c9", "c2", "c3"}


def test_wrong_shaped_file_gives_clear_error(valid_raw: Path) -> None:
    path = valid_raw / "cards.json"
    path.write_text(json.dumps({"cards": []}), encoding="utf-8")
    manifest = json.loads((valid_raw / "manifest.json").read_text())
    manifest["files"]["cards.json"] = sha256_of(path)  # checksum matches, so the shape check is what fails
    (valid_raw / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(PipelineError, match="missing the key"):
        validate_raw(valid_raw)


def test_malformed_manifest_gives_clear_error(valid_raw: Path) -> None:
    (valid_raw / "manifest.json").write_text("{}", encoding="utf-8")
    with pytest.raises(PipelineError, match="missing the key"):
        validate_raw(valid_raw)


def test_empty_download_is_an_error(tmp_path: Path) -> None:
    message = errors_for(tmp_path, [])
    assert "cards.json: contains no items" in message


def test_download_without_sets_is_an_error(tmp_path: Path) -> None:
    message = errors_for(tmp_path, [make_card(1)], sets=[])
    assert "sets.json: contains no items" in message


def test_tokens_are_left_out_of_the_catalog(tmp_path: Path) -> None:
    cards = [make_card(1), make_card(2, name="Recruit // Buff", **{"classification.supertype": "Token"})]
    catalog = validate_raw(write_raw(tmp_path / "raw", cards, total=2, sets=[dict(BASE_SET, card_count=2)]))
    assert [card.id for card in catalog.cards] == ["c1"]
    assert any("left out 1 token card" in str(p) for p in catalog.warnings)
