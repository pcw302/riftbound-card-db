"""Card detection tests, on generated photos (no real card images or model needed)."""

import numpy as np
import pytest
from PIL import Image, ImageDraw

from riftbound_card_db.vision.detect import OUTPUT_SIZE, detect_cards, flatten, looks_like_card, order_corners
from riftbound_card_db.vision.evaluate import iou, matching_truth
from riftbound_card_db.vision.synthetic import simulate_scene


def fake_card(colour: tuple[int, int, int]) -> Image.Image:
    """A card-shaped image with a black border and a coloured middle, like a real Riftbound card."""
    card = Image.new("RGB", (372, 520), (10, 10, 10))
    ImageDraw.Draw(card).rectangle((18, 18, 354, 502), fill=colour)
    return card


def rectangle(cx: float, cy: float, w: float, h: float, degrees: float) -> np.ndarray:
    theta = np.radians(degrees)
    half = np.array([[-w, -h], [w, -h], [w, h], [-w, h]]) / 2
    rotation = np.array([[np.cos(theta), -np.sin(theta)], [np.sin(theta), np.cos(theta)]])
    corners: np.ndarray = half @ rotation.T + [cx, cy]
    return corners.astype(np.float32)


def test_order_corners_is_clockwise_from_top_left() -> None:
    shuffled = np.array([[100, 200], [0, 0], [0, 200], [100, 0]], dtype=np.float32)
    assert order_corners(shuffled).tolist() == [[0, 0], [100, 0], [100, 200], [0, 200]]


def test_card_shape_checks() -> None:
    area = 1600 * 1200
    assert looks_like_card(order_corners(rectangle(800, 600, 300, 420, 20)), area)  # a tilted card
    assert not looks_like_card(order_corners(rectangle(800, 600, 400, 400, 0)), area)  # square
    assert not looks_like_card(order_corners(rectangle(800, 600, 30, 42, 0)), area)  # too small
    skewed = np.array([[0, 0], [300, 0], [700, 420], [400, 420]], dtype=np.float32)  # parallelogram
    assert not looks_like_card(skewed, area)


def test_flatten_stands_a_sideways_card_up() -> None:
    photo = np.zeros((600, 800, 3), dtype=np.uint8)
    photo[200:400, 100:380] = 255  # a white card lying on its long side (280 wide, 200 tall)
    corners = np.array([[100, 200], [380, 200], [380, 400], [100, 400]], dtype=np.float32)
    crop = flatten(photo, corners)
    assert crop.size == OUTPUT_SIZE
    assert np.asarray(crop).mean() > 250  # all card, no table


@pytest.mark.parametrize("light_table", [True, False])
def test_finds_every_card_in_a_scene(light_table: bool) -> None:
    cards = [fake_card(c) for c in [(200, 40, 40), (40, 160, 60), (50, 70, 200), (220, 200, 60)]]
    scene, truth = simulate_scene(cards, np.random.default_rng(3), light_table=light_table)
    detections = detect_cards(scene)
    matched = [matching_truth(d.corners, truth) for d in detections]
    assert sorted(m for m in matched if m is not None) == [0, 1, 2, 3] and None not in matched
    assert all(d.crop.size == OUTPUT_SIZE for d in detections)


def test_empty_table_has_no_cards() -> None:
    scene, _ = simulate_scene([], np.random.default_rng(0), light_table=True)
    assert detect_cards(scene) == []


def test_iou() -> None:
    a = rectangle(100, 100, 100, 100, 0)
    assert iou(a, a) == pytest.approx(1.0)
    assert iou(a, rectangle(150, 100, 100, 100, 0)) == pytest.approx(1 / 3, abs=0.01)  # half overlap
    assert iou(a, rectangle(500, 500, 100, 100, 0)) == 0.0
