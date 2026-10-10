"""AI detector: realistic training scenes, the dataset format, and the trained model."""

from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw

from riftbound_card_db.errors import PipelineError
from riftbound_card_db.vision.ai_detect import AIDetector
from riftbound_card_db.vision.evaluate import matching_truth, touching
from riftbound_card_db.vision.synthetic import overlap_share, simulate_realistic_scene
from riftbound_card_db.vision.train_detector import DETECTOR_PATH, label_line, write_dataset
from test_detect import fake_card, rectangle

COLOURS = [(200, 40, 40), (40, 160, 60), (50, 70, 200), (220, 200, 60), (150, 60, 160)]


def test_realistic_scene_is_reproducible_and_consistent() -> None:
    cards = [fake_card(c) for c in COLOURS]
    first, corners, kept = simulate_realistic_scene(cards, np.random.default_rng(1))
    second, _, _ = simulate_realistic_scene(cards, np.random.default_rng(1))
    assert np.array_equal(np.asarray(first), np.asarray(second))
    assert len(corners) == len(kept) and kept == sorted(set(kept))
    w, h = first.size
    for c in corners:
        assert (c[:, 0] > 0).all() and (c[:, 0] < w).all() and (c[:, 1] > 0).all() and (c[:, 1] < h).all()
    for i, a in enumerate(corners):  # cards may touch or overlap, but never cover much of each other
        assert all(overlap_share(a, b) <= 0.15 for b in corners[i + 1:])


def test_label_line_is_yolo_obb_format() -> None:
    corners = np.array([[10, 20], [110, 20], [110, 160], [10, 160]], dtype=np.float32)
    assert label_line(corners, 200, 200) == "0 0.050000 0.100000 0.550000 0.100000 0.550000 0.800000 0.050000 0.800000"


def test_write_dataset(tmp_path: Path) -> None:
    image_dir = tmp_path / "cards"
    image_dir.mkdir()
    for n, colour in enumerate(COLOURS):
        fake_card(colour).save(image_dir / f"{n}.jpg")
    data_yaml = write_dataset(image_dir, tmp_path / "dataset", train_photos=3, val_photos=1, seed=0)
    assert "names:\n  0: card" in data_yaml.read_text()
    labels = sorted((tmp_path / "dataset" / "labels" / "train").glob("*.txt"))
    assert len(labels) == 3 and len(list((tmp_path / "dataset" / "images" / "val").glob("*.jpg"))) == 1
    for label in labels:
        for line in label.read_text().splitlines():
            values = [float(v) for v in line.split()]
            assert values[0] == 0 and len(values) == 9 and all(0 <= v <= 1 for v in values[1:])


def test_write_dataset_needs_card_images(tmp_path: Path) -> None:
    with pytest.raises(PipelineError, match="No card images"):
        write_dataset(tmp_path, tmp_path / "dataset", 1, 1, seed=0)


def test_touching() -> None:
    a = rectangle(100, 100, 100, 140, 0)
    assert touching(0, [a, rectangle(200, 100, 100, 140, 0)])  # side by side, edges meet
    assert not touching(0, [a, rectangle(400, 100, 100, 140, 0)])


def test_missing_model_gives_clear_error(tmp_path: Path) -> None:
    with pytest.raises(PipelineError, match="detector .* is missing") as exc:
        AIDetector(tmp_path / "nope.pt")
    assert "--detector classic" in exc.value.fix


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


@pytest.mark.skipif(not DETECTOR_PATH.is_file(), reason="trained detector not present")
def test_trained_model_separates_touching_cards() -> None:
    cards = [card_like_fake(c) for c in COLOURS[:4]]
    found_touching = total_touching = 0
    for seed in range(5):
        scene, corners, _ = simulate_realistic_scene(cards, np.random.default_rng(100 + seed))
        matched = {matching_truth(d.corners, corners) for d in AIDetector().detect(scene)}
        for i in range(len(corners)):
            if touching(i, corners):
                total_touching += 1
                found_touching += i in matched
    assert total_touching > 0 and found_touching / total_touching >= 0.8
