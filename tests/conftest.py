"""Shared test helpers: build small, valid raw folders that each test can break on purpose."""

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from riftbound_card_db.catalog.fetch import sha256_of

BASE_CARD: dict[str, Any] = {
    "id": "c1",
    "name": "Test Unit",
    "riftbound_id": "tst-001-003",
    "tcgplayer_id": "1001",
    "collector_number": 1,
    "attributes": {"energy": 2, "might": 3, "power": None},
    "classification": {"type": "Unit", "supertype": None, "rarity": "Common", "domain": ["Fury"]},
    "text": {"rich": "<p>Hi</p>", "plain": "Hi", "flavour": None},
    "set": {"set_id": "TST", "label": "Test Set"},
    "media": {"image_url": "https://example.com/c1.png", "artist": "Someone", "accessibility_text": "x"},
    "tags": ["Test"],
    "orientation": "portrait",
    "metadata": {
        "clean_name": "Test Unit", "updated_on": "2026-01-01T00:00:00+00:00",
        "alternate_art": False, "overnumbered": False, "signature": False,
    },
    "new": False,
}

BASE_SET: dict[str, Any] = {
    "id": "s1", "name": "Test Set", "set_id": "TST", "card_count": 3,
    "tcgplayer_id": None, "cardmarket_id": None, "published_on": "2026-01-01T00:00:00",
}


def make_card(n: int, **overrides: Any) -> dict[str, Any]:
    """A valid card numbered n. Nested fields can be overridden with dotted keys, e.g. 'classification.rarity'."""
    card = copy.deepcopy(BASE_CARD)
    card.update(id=f"c{n}", riftbound_id=f"tst-{n:03d}-003", collector_number=n, tcgplayer_id=str(1000 + n))
    card["media"]["image_url"] = f"https://example.com/c{n}.png"
    for key, value in overrides.items():
        target: Any = card  # Any: it's a dict at each step, but nested ones hold mixed types
        *parents, last = key.split(".")
        for p in parents:
            target = target[p]
        target[last] = value
    return card


def write_raw(
    folder: Path, cards: list[dict[str, Any]], sets: list[dict[str, Any]] | None = None, total: int | None = None
) -> Path:
    """Write a raw folder in exactly the format fetch.py produces, with a correct manifest."""
    folder.mkdir(parents=True, exist_ok=True)
    sets = sets if sets is not None else [copy.deepcopy(BASE_SET)]
    files = {
        "cards.json": {"total": len(cards) if total is None else total, "items": cards},
        "sets.json": {"total": len(sets), "items": sets},
    }
    for name, data in files.items():
        (folder / name).write_text(json.dumps(data), encoding="utf-8")
    manifest = {"source": "test", "fetched_at": "2026-01-01T00:00:00+00:00",
                "files": {name: sha256_of(folder / name) for name in files}}
    (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return folder


@pytest.fixture
def valid_raw(tmp_path: Path) -> Path:
    return write_raw(tmp_path / "raw" / "20260101T000000Z", [make_card(1), make_card(2), make_card(3)])
