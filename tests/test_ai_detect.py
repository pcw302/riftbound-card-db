"""AI detector: realistic training scenes, the dataset format, and the trained model."""

from io import BytesIO
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, UnidentifiedImageError

from conftest import card_like_fake, fake_card, rectangle
from riftbound_card_db.errors import PipelineError
from riftbound_card_db.vision.ai_detect import AIDetector
from riftbound_card_db.vision.telemetry import disable_ultralytics_telemetry, stop_ultralytics_installs
from riftbound_card_db.vision.evaluate import matching_truth, touching
from riftbound_card_db.vision.synthetic import overlap_share, simulate_realistic_scene
from riftbound_card_db.vision.train_detector import DETECTOR_PATH, label_line, write_dataset

COLOURS = [(200, 40, 40), (40, 160, 60), (50, 70, 200), (220, 200, 60), (150, 60, 160)]


def test_realistic_scene_is_reproducible_and_consistent() -> None:
    cards = [fake_card(c) for c in COLOURS]
    first, corners, kept = simulate_realistic_scene(cards, np.random.default_rng(1))
    second, _, _ = simulate_realistic_scene(cards, np.random.default_rng(1))
    assert np.array_equal(np.asarray(first), np.asarray(second))
    assert len(corners) == len(kept)
    assert kept == sorted(set(kept))  # in order, no repeats
    w, h = first.size
    for card_corners in corners:
        xs, ys = card_corners[:, 0], card_corners[:, 1]
        assert (xs > 0).all() and (xs < w).all()  # inside the photo horizontally
        assert (ys > 0).all() and (ys < h).all()  # and vertically
    # Cards may touch or overlap, but never cover much of each other.
    for i, a in enumerate(corners):
        for b in corners[i + 1:]:  # each pair once
            assert overlap_share(a, b) <= 0.15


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
    assert len(labels) == 3
    assert len(list((tmp_path / "dataset" / "images" / "val").glob("*.jpg"))) == 1
    for label in labels:
        for line in label.read_text().splitlines():
            values = [float(v) for v in line.split()]
            assert len(values) == 9  # class number + 4 corners x (x, y)
            assert values[0] == 0  # class 0 = card
            assert all(0 <= v <= 1 for v in values[1:])  # fractions of the photo size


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


@pytest.mark.skipif(not DETECTOR_PATH.is_file(), reason="trained detector not present")
def test_trained_model_separates_touching_cards() -> None:
    cards = [card_like_fake(c) for c in COLOURS[:4]]
    found_touching = 0
    total_touching = 0
    for seed in range(5):
        scene, corners, _ = simulate_realistic_scene(cards, np.random.default_rng(100 + seed))
        matched = {matching_truth(d.corners, corners) for d in AIDetector().detect(scene)}
        for i in range(len(corners)):
            if touching(i, corners):
                total_touching += 1
                if i in matched:
                    found_touching += 1
    assert total_touching > 0
    assert found_touching / total_touching >= 0.8


def test_telemetry_is_switched_off() -> None:
    from ultralytics.utils import SETTINGS
    from ultralytics.utils.events import events

    events.enabled = True  # pretend a fresh machine, where events are on
    disable_ultralytics_telemetry()
    assert events.enabled is False
    assert SETTINGS["sync"] is False


def test_a_bad_photo_never_installs_a_package(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ultralytics replaces Image.open with a version that installs pi-heif when a file won't open."""
    from ultralytics.utils import checks, patches

    installs: list[str] = []
    monkeypatch.setattr(checks, "check_requirements", lambda package: installs.append(package))
    monkeypatch.setattr(checks, "AUTOINSTALL", True)  # pretend a fresh start
    monkeypatch.setattr(patches, "_pil_plugins_registered", False)
    stop_ultralytics_installs()
    assert checks.AUTOINSTALL is False
    with pytest.raises(UnidentifiedImageError):
        Image.open(BytesIO(b"not a photo"))
    assert installs == []


def test_install_detector_replaces_the_model_in_use(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from riftbound_card_db.admin import compare
    from riftbound_card_db.vision import train_detector

    in_use = tmp_path / "models" / "card_detector.pt"
    # install_detector lives in admin/compare.py (train_detector re-exports it): patch it there,
    # never touch the real model in a test.
    monkeypatch.setattr(compare, "DETECTOR_PATH", in_use)
    new_weights = tmp_path / "best.pt"
    new_weights.write_bytes(b"new model")
    assert train_detector.install_detector(new_weights) == in_use
    assert in_use.read_bytes() == b"new model"
