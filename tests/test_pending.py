"""Folders for reviews in progress (web/pending.py)."""

from pathlib import Path

import pytest

from riftbound_card_db.errors import NotFound
from riftbound_card_db.web.pending import PendingFolders


@pytest.fixture
def pending(tmp_path: Path) -> PendingFolders:
    return PendingFolders(tmp_path / "pending", "thing", "Start again.")


def test_create_find_and_remove(pending: PendingFolders) -> None:
    token, folder = pending.create()
    assert folder.is_dir() and pending.folder(token) == folder
    pending.remove(token)
    with pytest.raises(NotFound, match="There is no thing to review"):
        pending.folder(token)


@pytest.mark.parametrize("token", ["", "..", "../pending", "a/b", "a b"])
def test_unsafe_or_unknown_tokens_are_not_found(pending: PendingFolders, token: str) -> None:
    pending.create()
    with pytest.raises(NotFound):
        pending.folder(token)


def test_only_the_same_user(pending: PendingFolders) -> None:
    pending.check_user(1, 1)
    with pytest.raises(NotFound):  # same answer as a missing review: nothing leaks
        pending.check_user(1, 2)
