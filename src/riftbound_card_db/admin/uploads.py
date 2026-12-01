"""Kept uploads (data/uploads/, web/uploads.py) as the admin Users page shows them.

Each upload is a folder `<UTC time>-<start of sha256>/` holding `photo.<ext>` and
`upload.json`. This only reads them; nothing here changes an upload. Thumbnails are made
once and kept in data/upload_thumbs/<folder>.jpg, outside the upload folders, which stay
exactly as the app wrote them (the nightly backup copies them as write-once files).
"""

import re
import uuid
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from riftbound_card_db.collection.scan import decode_photo
from riftbound_card_db.errors import NotFound, PipelineError
from riftbound_card_db.files import read_json_object

# A folder name as keep_upload makes it; anything else in a URL is refused, so a request
# can never reach a file outside data/uploads/.
FOLDER_NAME = re.compile(r"\d{8}T\d{12}Z-[0-9a-f]{12}")
THUMB_SIZE = (320, 320)  # fits inside; enough for a grid of small pictures
THUMB_QUALITY = 80


@dataclass(frozen=True)
class Upload:
    folder: str
    user_id: int | None  # None when upload.json is damaged
    uploaded_at: str
    photo_file: str | None  # e.g. "photo.jpg"; None if the photo is missing
    photo_sha256: str
    cards_found: int
    error: str | None  # the scanner's message (no card found ...), or why upload.json couldn't be read

    def saved(self, saved_photo_files: set[str]) -> bool:
        """Was this photo saved as a scan? Saved scans store the photo as <sha256><suffix>."""
        return any(name.startswith(self.photo_sha256) for name in saved_photo_files) if self.photo_sha256 else False


def read_upload(folder: Path) -> Upload:
    photo = next((p.name for p in sorted(folder.glob("photo.*"))), None)
    try:
        record = read_json_object(folder / "upload.json", ("user_id", "uploaded_at", "photo_sha256", "cards", "error"),
                                  "It was written by the web app; nothing to fix unless many are damaged.")
        cards = record["cards"]
        return Upload(folder.name, int(record["user_id"]), str(record["uploaded_at"]), photo,
                      str(record["photo_sha256"]), len(cards) if isinstance(cards, list) else 0,
                      None if record["error"] is None else str(record["error"]))
    except (PipelineError, TypeError, ValueError) as e:
        # One damaged record is listed with the reason instead of breaking the whole page.
        reason = e.message if isinstance(e, PipelineError) else f"upload.json has a wrong value ({e})."
        return Upload(folder.name, None, folder.name[:15], photo, "", 0, reason)


def list_uploads(uploads_dir: Path) -> list[Upload]:
    """Every kept upload, newest first (folder names start with the UTC time)."""
    if not uploads_dir.is_dir():
        return []
    folders = [f for f in uploads_dir.iterdir() if f.is_dir() and FOLDER_NAME.fullmatch(f.name)]
    return [read_upload(f) for f in sorted(folders, key=lambda f: f.name, reverse=True)]


def upload_photo(uploads_dir: Path, folder: str) -> Path:
    """The photo file of one upload, or NotFound (also for a folder name keep_upload can't make)."""
    if not FOLDER_NAME.fullmatch(folder):
        raise NotFound("There is no such upload.", "Pick one from the admin Users page.")
    photo = next(iter(sorted((uploads_dir / folder).glob("photo.*"))), None)
    if photo is None:
        raise NotFound("That upload has no photo.", "Pick one from the admin Users page.")
    return photo


def thumbnail(uploads_dir: Path, thumbs_dir: Path, folder: str) -> Path:
    """A small JPEG of the upload's photo, made on first request and then reused.
    Phone photos are 3-8 MB, and HEIC can't be shown by most browsers; the thumbnail is
    a small JPEG either way, turned the right way up like a scan."""
    photo = upload_photo(uploads_dir, folder)
    thumb = thumbs_dir / f"{folder}.jpg"
    if not thumb.is_file():
        image = decode_photo(photo.read_bytes(), photo.name)  # raises PipelineError for a damaged photo
        image.thumbnail(THUMB_SIZE, Image.Resampling.LANCZOS)
        thumbs_dir.mkdir(parents=True, exist_ok=True)
        # A temporary name of its own, so two requests at once never write the same file;
        # each then renames a complete thumbnail into place, and the last one wins.
        partial = thumbs_dir / f"{folder}.{uuid.uuid4().hex}.tmp"
        image.save(partial, "JPEG", quality=THUMB_QUALITY)
        partial.replace(thumb)
    return thumb
