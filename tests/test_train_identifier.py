"""The identification layer: measuring it, training it on toy data, installing and loading it."""

from pathlib import Path

import numpy as np
import pytest

from riftbound_card_db.errors import PipelineError
from riftbound_card_db.vision import train_identifier
from riftbound_card_db.vision.index import load_head, project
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
    monkeypatch.setattr(train_identifier, "HEAD_PATH", in_use)  # never touch the real layer in a test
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
