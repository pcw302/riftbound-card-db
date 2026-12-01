"""Shared test helpers: small, valid raw folders that each test can break on purpose,
plus fake cards and a fake embedder for the vision and scan tests."""

import copy
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import numpy as np
import pytest
from PIL import Image, ImageDraw

from riftbound_card_db.catalog.prices import TCGCSV_URL, USER_AGENT
from riftbound_card_db.files import sha256_of

if TYPE_CHECKING:  # for the type hint only; importing it for real loads FastAPI
    from web_helpers import FakeGoogle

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
        # "classification.rarity" -> parents ["classification"], last "rarity"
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
    if sets is None:
        sets = [copy.deepcopy(BASE_SET)]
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


# --- Fake cards and a fake embedder, shared by the vision and scan tests ----------


def fake_card(colour: tuple[int, int, int]) -> Image.Image:
    """A card-shaped image with a black border and a coloured middle, like a real Riftbound card."""
    card = Image.new("RGB", (372, 520), (10, 10, 10))
    ImageDraw.Draw(card).rectangle((18, 18, 354, 502), fill=colour)
    return card


def card_like_fake(colour: tuple[int, int, int]) -> Image.Image:
    """A fake card laid out like a real one: black border, artwork, title bar, text box, cost circle.

    The trained detector learned what real cards look like, so a plain coloured
    rectangle (fake_card) is a poor stand-in for testing it.
    """
    card = Image.new("RGB", (372, 520), (12, 12, 14))  # black border
    draw = ImageDraw.Draw(card)
    darker = (colour[0] // 2, colour[1] // 2, colour[2] // 2)
    draw.rectangle((16, 16, 356, 290), fill=colour)  # artwork
    for offset in range(0, 274, 18):
        draw.line((16, 16 + offset, 356, 290 - offset), fill=darker, width=6)  # some detail in the artwork
    draw.rectangle((16, 290, 356, 330), fill=(90, 60, 140))  # title bar
    draw.rectangle((16, 330, 356, 500), fill=(235, 228, 214))  # text box
    for y in range(350, 480, 22):
        draw.line((40, y, 330, y), fill=(60, 60, 60), width=4)  # lines of rules text
    draw.ellipse((24, 24, 74, 74), fill=(230, 230, 230))  # energy cost circle
    return card


def rectangle(cx: float, cy: float, w: float, h: float, degrees: float) -> np.ndarray:
    """Corners of a w x h rectangle centred on (cx, cy) and turned by `degrees`, clockwise from top-left."""
    theta = np.radians(degrees)
    half = np.array([[-w, -h], [w, -h], [w, h], [-w, h]]) / 2  # corners relative to the centre
    rotation = np.array([[np.cos(theta), -np.sin(theta)], [np.sin(theta), np.cos(theta)]])
    corners: np.ndarray = half @ rotation.T + [cx, cy]
    return corners.astype(np.float32)


class HalvesEmbedder:
    """Fake embedder: an image's "vector" is the average colour of its top and bottom halves.

    That makes it sensitive to rotation, like CLIP, so rotation logic can be
    tested without the real model.
    """

    def embed(self, images: list[Image.Image]) -> np.ndarray:
        vectors = np.zeros((len(images), 512), dtype=np.float32)
        for i, image in enumerate(images):
            pixels = np.asarray(image.convert("RGB"), dtype=np.float32)
            half = pixels.shape[0] // 2
            vectors[i, :3] = pixels[:half].mean(axis=(0, 1))
            vectors[i, 3:6] = pixels[half:].mean(axis=(0, 1))
            vectors[i, 6] = 100.0 if image.width > image.height else 0.0  # shape matters too
        # Make every row unit length, like CLIP's output.
        return vectors / np.linalg.norm(vectors, axis=1, keepdims=True)


@pytest.fixture
def small_catalog_db(tmp_path: Path) -> Path:
    """A built catalog.db holding cards c1, c2, c3 and c4 (for tests that only need valid card ids)."""
    from riftbound_card_db.catalog.build import build_db
    from riftbound_card_db.catalog.checks import validate_raw

    cards = [make_card(n) for n in (1, 2, 3, 4)]
    path = tmp_path / "small_catalog.db"
    build_db(validate_raw(write_raw(tmp_path / "small_catalog_raw", cards)), path)
    return path


@pytest.fixture
def text_catalog_db(tmp_path: Path) -> Path:
    """A catalog for matching printed or typed text (codes, names, TCGplayer ids) to cards."""
    from riftbound_card_db.catalog.build import build_db
    from riftbound_card_db.catalog.checks import validate_raw

    cards = [
        make_card(1, name="Lunar Boon", riftbound_id="unl-125-219", **{"set.set_id": "TST"}),
        # The promo printing: same picture and TCGplayer product as the normal one, as in the real catalog.
        make_card(2, name="Lunar Boon", riftbound_id="opp-125-219", tcgplayer_id="1001",
                  **{"media.image_url": "https://example.com/c1.png"}),
        make_card(3, name="Anivia - Primal", riftbound_id="ogn-148-298"),
        make_card(4, name="Calm Rune (Alternate Art)", riftbound_id="ogn-042a-298"),
        make_card(5, name="Warwick - Hunter", riftbound_id="ogn-300-298"),
        make_card(6, name="Sigil of the Storm", riftbound_id="sfd-t03", tcgplayer_id=None),
    ]
    path = tmp_path / "text_catalog.db"
    build_db(validate_raw(write_raw(tmp_path / "text_catalog_raw", cards)), path)
    return path


# Cards for the deck builder tests (deck_catalog_db): a Jinx Legend (Chaos + Fury), two Jinx
# champions (one also printed in Metal), a Vi champion, a Jinx Signature spell, cards in and
# out of the domains, three basic runes, four battlefields (one banned), Neeko and three more Legends. Ids are d1..d20.
DECK_CARDS: list[tuple[str, dict[str, Any]]] = [
    ("Jinx - Loose Cannon", {"classification.type": "Legend", "classification.supertype": "Champion",
                             "classification.domain": ["Chaos", "Fury"], "tags": ["Jinx"]}),
    ("Jinx - Rebel", {"classification.supertype": "Champion", "tags": ["Jinx", "Zaun"]}),
    ("Jinx - Rebel (Metal)", {"classification.supertype": "Champion", "tags": ["Jinx", "Zaun"]}),
    ("Jinx, Demolitionist", {"classification.supertype": "Champion", "classification.domain": ["Chaos"],
                             "tags": ["Jinx"]}),
    ("Vi - Enforcer", {"classification.supertype": "Champion", "tags": ["Vi"]}),
    ("Super Mega Death Rocket!", {"classification.type": "Spell", "classification.supertype": "Signature",
                                  "classification.domain": ["Chaos", "Fury"], "tags": ["Jinx"]}),
    ("Fury Brawler", {}),
    ("Chaos Trick", {"classification.type": "Spell", "classification.domain": ["Chaos"], "tags": []}),
    ("Calm Monk", {"classification.domain": ["Calm"], "tags": []}),
    ("Fury Rune", {"classification.type": "Rune", "classification.supertype": "Basic", "tags": []}),
    ("Chaos Rune", {"classification.type": "Rune", "classification.supertype": "Basic",
                    "classification.domain": ["Chaos"], "tags": []}),
    ("Calm Rune", {"classification.type": "Rune", "classification.supertype": "Basic",
                   "classification.domain": ["Calm"], "tags": []}),
    ("Battlefield One", {"classification.type": "Battlefield", "classification.domain": ["Colorless"], "tags": []}),
    ("Battlefield Two", {"classification.type": "Battlefield", "classification.domain": ["Colorless"], "tags": []}),
    ("Battlefield Three", {"classification.type": "Battlefield", "classification.domain": ["Colorless"], "tags": []}),
    ("Reaver's Row", {"classification.type": "Battlefield", "classification.domain": ["Colorless"], "tags": []}),
    # Neeko (a deck with her takes 3 extra Legends) and three Legends to choose for her.
    ("Neeko, Blending In", {"classification.supertype": "Champion", "classification.domain": ["Colorless"],
                            "tags": ["Neeko"]}),
    ("Vi - Piltover Enforcer", {"classification.type": "Legend", "classification.supertype": "Champion",
                                "classification.domain": ["Body", "Fury"], "tags": ["Vi"]}),
    ("Annie - Dark Child", {"classification.type": "Legend", "classification.supertype": "Champion",
                            "classification.domain": ["Chaos", "Fury"], "tags": ["Annie"]}),
    ("Teemo - Swift Scout", {"classification.type": "Legend", "classification.supertype": "Champion",
                             "classification.domain": ["Mind", "Chaos"], "tags": ["Teemo"]}),
]


@pytest.fixture
def deck_catalog_db(tmp_path: Path) -> Path:
    """A built catalog.db with the DECK_CARDS above as d1..d20 (in that order)."""
    from riftbound_card_db.catalog.build import build_db
    from riftbound_card_db.catalog.checks import validate_raw

    cards = []
    for n, (name, overrides) in enumerate(DECK_CARDS, start=1):
        card = make_card(n, name=name, **overrides)
        card["id"] = f"d{n}"
        card["riftbound_id"] = f"tst-{n:03d}-{len(DECK_CARDS):03d}"  # numbers up to the set's total: none overnumbered
        if card["classification"]["type"] in ("Battlefield",):
            card["orientation"] = "landscape"
        cards.append(card)
    path = tmp_path / "deck_catalog.db"
    build_db(validate_raw(write_raw(tmp_path / "deck_catalog_raw", cards, total=len(cards))), path)
    return path


# --- A fake tcgcsv.com, for the price tests ---------------------------------------------

# Group 1 prices c1 (tcgplayer 1001) in both finishes and c2 (1002) only in foil.
# c3 (1003) has no price; c4 has no TCGplayer id at all.
PRICES = {
    1: [
        {"productId": 1001, "subTypeName": "Normal", "marketPrice": 0.25, "lowPrice": 0.1, "midPrice": 0.3, "highPrice": 2.0},
        {"productId": 1001, "subTypeName": "Foil", "marketPrice": 3.5, "lowPrice": 2.0, "midPrice": 4.0, "highPrice": 9.0},
        {"productId": 1002, "subTypeName": "Foil", "marketPrice": 120.0, "lowPrice": 99.0, "midPrice": 130.0, "highPrice": 200.0},
    ],
    2: [{"productId": 9999, "subTypeName": "Normal", "marketPrice": None, "lowPrice": None, "midPrice": None, "highPrice": None}],
}


def fake_tcgcsv(
    prices: dict[int, list[dict[str, object]]] = PRICES,
    seen: list[httpx.Request] | None = None,
    products: dict[int, list[dict[str, object]]] | None = None,
) -> httpx.Client:
    """A fake tcgcsv. Every group is set "TST" (the test cards' set); `products` gives
    groups' product lists (default: none), see `product()`."""
    def answer(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        path = request.url.path
        if path == "/last-updated.txt":
            return httpx.Response(200, text="2026-10-21T20:05:22+0000\n")
        if path == "/tcgplayer/89/groups":
            groups = [{"groupId": g, "abbreviation": "TST"} for g in prices]
            return httpx.Response(200, json={"success": True, "results": groups})
        group = int(path.split("/")[3])
        if path.endswith("/products"):
            return httpx.Response(200, json={"success": True, "results": (products or {}).get(group, [])})
        return httpx.Response(200, json={"success": True, "results": prices[group]})

    return httpx.Client(base_url=TCGCSV_URL, transport=httpx.MockTransport(answer), headers={"User-Agent": USER_AGENT})


def product(product_id: int, number: str | None) -> dict[str, object]:
    """A tcgcsv product; `number` as TCGplayer prints it ("004/003"), None for sealed product."""
    extended = [] if number is None else [{"name": "Number", "displayName": "Card Number", "value": number}]
    return {"productId": product_id, "name": f"Product {product_id}", "extendedData": extended}


@pytest.fixture
def google() -> "FakeGoogle":
    """A fake Google sign-in for the web tests (see web_helpers.py)."""
    from web_helpers import FakeGoogle  # imported here so non-web tests don't load FastAPI

    return FakeGoogle()
