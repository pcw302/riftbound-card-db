"""The project folders are found from the code's location, not the current directory."""

import os
from pathlib import Path

import pytest

from riftbound_card_db.paths import DATA_DIR, MODELS_DIR, PROJECT_ROOT
from riftbound_card_db.vision.train_detector import DETECTOR_PATH


def test_project_root_is_the_repository() -> None:
    assert (PROJECT_ROOT / "pyproject.toml").is_file()
    assert DATA_DIR == PROJECT_ROOT / "data"
    assert MODELS_DIR == PROJECT_ROOT / "models"
    assert DETECTOR_PATH.parent == MODELS_DIR


def test_paths_do_not_depend_on_the_current_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert os.getcwd() == str(tmp_path)
    assert DETECTOR_PATH.is_absolute()
    assert DATA_DIR.is_absolute()
