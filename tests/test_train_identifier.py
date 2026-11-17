"""The identification layer: measuring it, training it on toy data, installing and loading it."""

from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image
import pytest

from riftbound_card_db.admin import compare
from riftbound_card_db.errors import PipelineError
from riftbound_card_db.vision import train_identifier
from riftbound_card_db.vision.index import Entry, Index, load_head, project
from conftest import HalvesEmbedder
from riftbound_card_db.vision.train_identifier import PhotoVectors, top1_accuracy, train_head


def unit_rows(matrix: np.ndarray) -> np.ndarray:
    normalised: np.ndarray = matrix / np.linalg.norm(matrix, axis=1, keepdims=True)
    return normalised.astype(np.float32)


def test_identity_layer_changes_nothing() -> None:
    vectors = unit_rows(np.random.default_rng(0).normal(size=(5, 512)))
    assert np.allclose(project(vectors, np.eye(512, dtype=np.float32)), vectors, atol=1e-6)


def test_top1_accuracy() -> None:
    official = np.eye(3, 512, dtype=np.float32)
    photos = official[[0, 1, 2, 2]]  # photo 3 is labelled as card 1 but looks like card 2
    assert top1_accuracy(photos, np.array([0, 1, 2, 1]), official, None) == 0.75


def test_training_fixes_a_systematic_distortion() -> None:
    """Photos are the official vectors pushed in one shared direction (like a colour cast):
    plain matching confuses them, and the trained layer should learn to undo it."""
    rng = np.random.default_rng(0)
    official = unit_rows(rng.normal(size=(40, 512)))
    cast = rng.normal(size=512) * 3  # the same distortion added to every photo
    rows = np.repeat(np.arange(40), 5)
    photos = unit_rows(official[rows] + cast + rng.normal(scale=0.4, size=(len(rows), 512)))
    data = PhotoVectors(photos, rows, np.zeros(len(rows), dtype=bool))

    before = top1_accuracy(photos, rows, official, None)
    head = train_head(data, official, epochs=30, seed=0)
    after = top1_accuracy(photos, rows, official, head)
    assert head.shape == (512, 512)
    assert after > before + 0.2


def test_install_head_replaces_the_layer_in_use(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    in_use = tmp_path / "models" / "identify_head.npy"
    # install_head lives in admin/compare.py (train_identifier re-exports it): patch it there,
    # never touch the real layer in a test.
    monkeypatch.setattr(compare, "HEAD_PATH", in_use)
    new_head = tmp_path / "new.npy"
    np.save(new_head, np.eye(512, dtype=np.float32))
    assert train_identifier.install_head(new_head) == in_use
    assert np.load(in_use).shape == (512, 512)


def test_layer_file_loading(tmp_path: Path) -> None:
    assert load_head(tmp_path / "missing.npy") is None  # no layer: plain CLIP is used
    good = tmp_path / "good.npy"
    np.save(good, np.eye(512, dtype=np.float32))
    assert load_head(good) is not None
    broken = tmp_path / "broken.npy"
    np.save(broken, np.zeros((3, 3), dtype=np.float32))
    with pytest.raises(PipelineError, match="not a 512 x 512"):
        load_head(broken)


def scan_index() -> Index:
    entries = [Entry(f"{n}.jpg", ids, False) for n, ids in (("a", ["c1"]), ("b", ["c2", "c2-promo"]), ("c", ["c3"]))]
    return Index(embeddings=np.eye(3, 512, dtype=np.float32), entries=entries)


def coloured_crop(colour: tuple[int, int, int]) -> Image.Image:
    return Image.new("RGB", (60, 80), colour)


def test_scan_vectors_repeat_to_target_share() -> None:
    from riftbound_card_db.admin.scan_data import ScanCrop

    crops = [
        ScanCrop(1, "c1", coloured_crop((200, 10, 10)), "1.jpg"),
        ScanCrop(1, "c2-promo", coloured_crop((10, 200, 10)), "1.jpg"),  # a second printing: same row as c2
        ScanCrop(2, "c3", coloured_crop((10, 10, 200)), "2.jpg"),
    ]
    data = train_identifier.scan_photo_vectors(crops, scan_index(), HalvesEmbedder(), simulated_count=270)
    assert len(data.rows) == 30  # 3 crops x 10 repeats = 10% of 300 training examples
    assert data.vectors.shape == (30, 512)
    assert sorted(set(data.rows.tolist())) == [0, 1, 2]
    assert data.rows.tolist().count(1) == 10
    assert not data.tough.any()


def test_card_not_in_index_is_skipped(capsys: pytest.CaptureFixture[str]) -> None:
    from riftbound_card_db.admin.scan_data import ScanCrop

    crops = [ScanCrop(1, "c1", coloured_crop((200, 10, 10)), "1.jpg"), ScanCrop(1, "gone", coloured_crop((1, 2, 3)), "1.jpg")]
    data = train_identifier.scan_photo_vectors(crops, scan_index(), HalvesEmbedder(), simulated_count=100)
    assert "skipped 1 scan card(s): not in the index" in capsys.readouterr().out
    assert set(data.rows.tolist()) == {0}
    assert len(data.rows) == 11  # one usable crop, repeated: 11 of 111 examples is about 10%


def test_report_mentions_scans_only_when_used() -> None:
    base: dict[str, Any] = dict(seed=0, photos_per_card=1, epochs=1, held_out_cards=1, trained_cards=1,
                trained_cards_before=0.5, trained_cards_after=0.6, held_out_before=0.5,
                held_out_after=0.6, held_out_tough_before=0.5, held_out_tough_after=0.6)
    assert "scan" not in train_identifier.format_training_report(train_identifier.TrainingReport(**base)).lower()
    with_scans = train_identifier.TrainingReport(**base, scan_cards=7)
    assert "7 real scan" in train_identifier.format_training_report(with_scans)


def test_held_out_cards_are_not_trained_on_from_scans(capsys: pytest.CaptureFixture[str]) -> None:
    from riftbound_card_db.admin.scan_data import ScanCrop

    crops = [ScanCrop(1, "c1", coloured_crop((200, 10, 10)), "1.jpg"), ScanCrop(1, "c3", coloured_crop((10, 10, 200)), "1.jpg")]
    data = train_identifier.scan_photo_vectors(
        crops, scan_index(), HalvesEmbedder(), simulated_count=100, excluded_rows=frozenset({2})
    )
    assert set(data.rows.tolist()) == {0}
    assert "skipped 1 scan card(s): card is held out of training" in capsys.readouterr().out
