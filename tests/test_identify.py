"""identify(), the photo simulator, and the benchmark, using a fake embedder.

The fake embedder (HalvesEmbedder in conftest.py) describes an image by the average colour of its top and
bottom halves. That makes it sensitive to rotation, like CLIP, so the rotation
logic can be tested without the real model.
"""

import sqlite3
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from conftest import HalvesEmbedder
from riftbound_card_db.vision import identify as identify_module
from riftbound_card_db.vision.evaluate import format_report, run_benchmark
from riftbound_card_db.vision.identify import (
    CONFIRM_BELOW,
    CONFIRM_BELOW_WITH_LAYER,
    Identification,
    Match,
    confirm_threshold,
    identify,
)
from riftbound_card_db.vision.index import Entry, Index
from riftbound_card_db.vision.detect import OUTPUT_SIZE
from riftbound_card_db.vision.synthetic import simulate_photo

RED, BLUE, GREEN, YELLOW, PURPLE = (220, 30, 30), (30, 30, 220), (30, 200, 30), (230, 220, 40), (140, 40, 160)


def two_tone(size: tuple[int, int], first: tuple[int, int, int], second: tuple[int, int, int]) -> Image.Image:
    """Portrait: first colour on top. Landscape: first colour on the left."""
    w, h = size
    image = Image.new("RGB", size, second)
    if h > w:
        first_half = (0, 0, w, h // 2)  # portrait: the top half
    else:
        first_half = (0, 0, w // 2, h)  # landscape: the left half
    image.paste(first, first_half)
    return image


def make_index(cards: dict[str, Image.Image]) -> Index:
    entries = [Entry(f"{name}.jpg", [name], im.width > im.height) for name, im in cards.items()]
    return Index(embeddings=HalvesEmbedder().embed(list(cards.values())), entries=entries)


CARDS = {
    "red_blue": two_tone((372, 520), RED, BLUE),
    "green": Image.new("RGB", (372, 520), GREEN),
    "battlefield": two_tone((520, 372), YELLOW, PURPLE),
}


def test_upright_card_is_found() -> None:
    # [result] = ... unpacks a one-item list (and fails if there isn't exactly one).
    [result] = identify([CARDS["red_blue"]], make_index(CARDS), HalvesEmbedder())
    assert result.best.entry.card_ids == ["red_blue"]
    assert result.rotation == 0
    assert result.best.score > 0.999
    assert len(result.matches) == 2  # only 2 portrait cards exist; the battlefield is never offered


def test_upside_down_card_is_found() -> None:
    [result] = identify([CARDS["red_blue"].rotate(180)], make_index(CARDS), HalvesEmbedder())
    assert result.best.entry.card_ids == ["red_blue"]
    assert result.rotation == 180


def test_battlefield_stood_on_its_side_is_found(monkeypatch: pytest.MonkeyPatch) -> None:
    # The fake embedder makes this battlefield look a lot like the red_blue portrait card
    # upright, which real CLIP doesn't (SKIP_SIDEWAYS_FROM), so always search sideways here.
    monkeypatch.setattr(identify_module, "SKIP_SIDEWAYS_FROM", 2.0)
    crop = CARDS["battlefield"].rotate(90, expand=True)  # what the detector will hand over: portrait
    [result] = identify([crop], make_index(CARDS), HalvesEmbedder())
    assert result.best.entry.card_ids == ["battlefield"]
    assert result.rotation in (90, 270)


class CountingEmbedder(HalvesEmbedder):
    def __init__(self) -> None:
        self.images = 0

    def embed(self, images: list[Image.Image]) -> np.ndarray:
        self.images += len(images)
        return super().embed(images)


def test_a_strong_upright_match_skips_the_sideways_search(monkeypatch: pytest.MonkeyPatch) -> None:
    """Sideways views only matter for battlefields; a crop already matched well upright
    isn't embedded sideways (half the CLIP work)."""
    index, crops = make_index(CARDS), [CARDS["green"], CARDS["red_blue"]]
    monkeypatch.setattr(identify_module, "SKIP_SIDEWAYS_FROM", -1.0)  # every upright match counts as strong
    embedder = CountingEmbedder()
    results = identify(crops, index, embedder)
    assert embedder.images == 2 * 2  # 0 and 180 only
    assert all(r.rotation in (0, 180) for r in results)
    monkeypatch.setattr(identify_module, "SKIP_SIDEWAYS_FROM", 2.0)  # none is strong enough
    embedder = CountingEmbedder()
    assert [r.best.entry.card_ids for r in identify(crops, index, embedder)] == [r.best.entry.card_ids for r in results]
    assert embedder.images == 2 * 4  # every rotation


def test_landscape_crop_is_stood_up_first() -> None:
    [result] = identify([CARDS["red_blue"].rotate(90, expand=True)], make_index(CARDS), HalvesEmbedder())
    assert result.best.entry.card_ids == ["red_blue"]


def test_sideways_views_only_match_landscape_cards() -> None:
    index = make_index(CARDS)
    query = HalvesEmbedder().embed([CARDS["green"]])
    results = index.nearest(query, k=1, landscape=True)
    best_entry, _score = results[0][0]  # first (only) query, best match
    assert best_entry.card_ids == ["battlefield"]  # the only landscape card, even though "green" is identical


def test_several_crops_keep_their_order() -> None:
    crops = [CARDS["green"], CARDS["red_blue"]]
    results = identify(crops, make_index(CARDS), HalvesEmbedder())
    assert [r.best.entry.card_ids for r in results] == [["green"], ["red_blue"]]
    assert identify([], make_index(CARDS), HalvesEmbedder()) == []


def test_low_score_needs_confirmation() -> None:
    entry = Entry("x.jpg", ["x"], False)
    assert Identification([Match(entry, CONFIRM_BELOW - 0.01)], 0).needs_confirmation
    assert not Identification([Match(entry, CONFIRM_BELOW + 0.01)], 0).needs_confirmation


def test_simulated_photos_are_reproducible() -> None:
    card = CARDS["red_blue"]
    first = simulate_photo(card, np.random.default_rng(42))
    second = simulate_photo(card, np.random.default_rng(42))
    different = simulate_photo(card, np.random.default_rng(43))
    assert np.array_equal(np.asarray(first), np.asarray(second))
    assert not np.array_equal(np.asarray(first), np.asarray(different))


def test_simulated_photo_is_a_portrait_crop() -> None:
    for seed in range(5):
        photo = simulate_photo(CARDS["battlefield"], np.random.default_rng(seed))
        assert photo.height > photo.width  # landscape cards come out stood on their side
        assert photo.width <= OUTPUT_SIZE[0] and photo.height <= OUTPUT_SIZE[1]


def test_benchmark_runs_end_to_end(tmp_path: Path) -> None:
    image_dir = tmp_path / "images"
    image_dir.mkdir()
    for name, image in CARDS.items():
        image.save(image_dir / f"{name}.jpg")
    db = tmp_path / "catalog.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE cards (id TEXT, name TEXT)")
    con.executemany("INSERT INTO cards VALUES (?, ?)", [(name, name.title()) for name in CARDS])
    con.commit()
    con.close()

    result = run_benchmark(db, image_dir, make_index(CARDS), HalvesEmbedder(), samples=3, seed=0)
    assert result.samples == 3
    assert 0 <= result.top1 <= result.top3 <= 1
    assert "Identification benchmark: 3 simulated photos, seed 0" in format_report(result)



def test_threshold_follows_the_identification_layer() -> None:
    plain = make_index(CARDS)
    with_layer = Index(embeddings=plain.embeddings, entries=plain.entries, head=np.eye(512, dtype=np.float32))
    assert confirm_threshold(plain) == CONFIRM_BELOW
    assert confirm_threshold(with_layer) == CONFIRM_BELOW_WITH_LAYER
    [result] = identify([CARDS["red_blue"]], with_layer, HalvesEmbedder())
    assert result.confirm_below == CONFIRM_BELOW_WITH_LAYER
