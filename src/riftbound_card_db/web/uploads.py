"""Keep every photo uploaded to /scan, for training models later (KEEP_UPLOADS=true in .env).

Saved scans already keep their photo (data/scans/) and the cards people confirmed. This
also keeps the photos that never get saved: reviews left without pressing Add, and photos
where no card was found. Those failures are the most useful ones for training the detector.

Each upload is its own folder, data/uploads/<UTC time>-<start of sha256>/, holding the
photo unchanged and upload.json with what the scanner found. The sha256 matches the name
of the photo in data/scans/ when the scan was saved, which links an upload to the cards
the person chose. It is meant for a test group that knows their photos are kept; turn it
off (KEEP_UPLOADS=false, the default) before opening the app to everyone.
"""

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from riftbound_card_db.collection.scan import ScannedCard


def keep_upload(uploads_dir: Path, user_id: int, photo_bytes: bytes, photo_suffix: str,
                cards: list[ScannedCard] | None, error: str | None = None) -> Path:
    """Save the photo and what the scanner made of it; returns the new folder.

    cards: what the scanner found, or None when it stopped with `error` (no card found,
    or a file that isn't a photo)."""
    now = datetime.now(timezone.utc)
    digest = hashlib.sha256(photo_bytes).hexdigest()
    # Microseconds plus the photo's hash: two uploads never get the same folder.
    folder = uploads_dir / f"{now.strftime('%Y%m%dT%H%M%S%fZ')}-{digest[:12]}"
    folder.mkdir(parents=True)
    (folder / f"photo{photo_suffix.lower()}").write_bytes(photo_bytes)
    found = [
        {
            "corners": card.detection.corners.round(1).tolist(),  # in the photo, clockwise from top-left
            "predicted_id": card.candidates[0].card.id if card.candidates else "",
            "picture_score": round(card.identification.best.score, 3),
            "source": card.source,  # how it was identified: code, name or image
        }
        for card in cards or []
    ]
    record = {
        "user_id": user_id,
        "uploaded_at": now.isoformat(),
        "photo_sha256": digest,
        "outcome": "error" if cards is None else "cards found",
        "error": error,
        "cards": found,
    }
    (folder / "upload.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
    return folder
