"""The real-photo benchmark's scoring and its checks on labels.json."""

import json
from pathlib import Path

import pytest

from riftbound_card_db.errors import PipelineError
from riftbound_card_db.vision.evaluate_real import read_labels, score_names


def test_score_ignores_order_and_counts_repeats() -> None:
    right, missed = score_names(["Lux", "Jinx", "Jinx"], ["Jinx", "Lux", "Teemo"])
    assert right == 2  # Lux once, Jinx once (only one Jinx was predicted)
    assert missed == ["Jinx"]


def test_missing_labels_file(tmp_path: Path) -> None:
    with pytest.raises(PipelineError, match="No .*labels.json") as exc:
        read_labels(tmp_path)
    assert "data/real_photos/" in exc.value.fix


def test_labels_must_match_photos(tmp_path: Path) -> None:
    (tmp_path / "labels.json").write_text(json.dumps({"gone.jpg": {"cards": ["Lux"]}}), encoding="utf-8")
    with pytest.raises(PipelineError, match="gone.jpg"):
        read_labels(tmp_path)


def test_labels_need_a_cards_list(tmp_path: Path) -> None:
    (tmp_path / "photo.jpg").write_bytes(b"")
    (tmp_path / "labels.json").write_text(json.dumps({"photo.jpg": {"cards": "Lux"}}), encoding="utf-8")
    with pytest.raises(PipelineError, match='needs a "cards" list'):
        read_labels(tmp_path)
