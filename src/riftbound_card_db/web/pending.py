"""Folders for work waiting for the user's review: a scan now, an imported list with bulk add.

Each review gets its own folder, root/<token>/, named by a random token that is also
the review page's address. This module owns what every kind of review needs the same:
making and checking tokens, giving someone else's review the same answer as a missing
one, and deleting reviews nobody finished. What goes *in* the folder (a JSON file, a
photo, crops) belongs to each feature (web/scanning.py for scans).
"""

import secrets
import shutil
import time
from pathlib import Path

from riftbound_card_db.errors import NotFound

PENDING_DAYS = 1  # unfinished reviews untouched for longer than this are deleted


class PendingFolders:
    def __init__(self, root: Path, what: str, fix: str) -> None:
        """root: where the folders go (e.g. data/pending_scans/). what: the kind of review,
        for messages ("scan"). fix: what to do when a review can't be found."""
        self.root = root
        self.what = what
        self.fix = fix

    def not_found(self) -> NotFound:
        """A missing review and someone else's get the same answer, so tokens can't be probed."""
        return NotFound(f"There is no {self.what} to review at this address.", self.fix)

    def create(self) -> tuple[str, Path]:
        """A new, empty folder and its token. Old abandoned folders are cleared first."""
        self.remove_old()
        token = secrets.token_urlsafe(16)
        folder = self.root / token
        folder.mkdir(parents=True)
        return token, folder

    def folder(self, token: str) -> Path:
        """The folder for a token from the address bar, or NotFound."""
        # Allow only the characters token_urlsafe makes, so ".." or "/" can't reach another folder.
        if not token or not all(c.isalnum() or c in "-_" for c in token):
            raise self.not_found()
        folder = self.root / token
        if not folder.is_dir():
            raise self.not_found()
        return folder

    def check_user(self, saved_user_id: int, user_id: int) -> None:
        """Only the person who started a review may open it (NotFound, not 403: see not_found)."""
        if saved_user_id != user_id:
            raise self.not_found()

    def remove(self, token: str) -> None:
        shutil.rmtree(self.root / token, ignore_errors=True)

    def remove_old(self, now: float | None = None) -> None:
        """Delete reviews nobody finished, so abandoned photos don't pile up. Age is the
        folder's modification time, which changes whenever a file in it is saved again,
        so a review someone is still working on is never deleted."""
        if not self.root.is_dir():
            return
        cutoff = (now if now is not None else time.time()) - PENDING_DAYS * 24 * 60 * 60
        for folder in self.root.iterdir():
            if folder.is_dir() and folder.stat().st_mtime < cutoff:
                shutil.rmtree(folder, ignore_errors=True)
