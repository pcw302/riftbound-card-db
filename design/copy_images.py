"""Fill design/img/ with the pictures the mockup uses (they're gitignored, like data/images/).

    uv run riftbound-card-db update          # first, so data/images/ exists
    uv run python design/copy_images.py
    uv run python -m http.server 8765 --bind 127.0.0.1 --directory design   # open http://localhost:8765

Card images are copied from data/images/ (the file names in mockup.js are the CDN
content hashes, so they're the same on every computer). The "Your photo" crops on
the Review screen are cut from data/real_photos/IMG_9360.jpeg by the AI detector;
without that photo the mockup shows the official card image instead.
"""

import re
import shutil
from pathlib import Path

from riftbound_card_db.errors import PipelineError
from riftbound_card_db.paths import DATA_DIR

DESIGN_DIR = Path(__file__).resolve().parent
IMG_DIR = DESIGN_DIR / "img"
SCAN_PHOTO = DATA_DIR / "real_photos" / "IMG_9360.jpeg"


def copy_card_images() -> int:
    names = sorted(set(re.findall(r"img/([0-9a-f]{40}-\d+x\d+\.jpg)", (DESIGN_DIR / "mockup.js").read_text())))
    missing = [name for name in names if not (DATA_DIR / "images" / name).is_file()]
    if missing:
        raise PipelineError(
            f"{len(missing)} card image(s) used by the mockup are not in data/images/.",
            "Run `uv run riftbound-card-db update` first.",
        )
    for name in names:
        shutil.copy(DATA_DIR / "images" / name, IMG_DIR / name)
    return len(names)


def make_scan_crops() -> int:
    """The Review screen's crops, made the same way `scan` makes them."""
    if not SCAN_PHOTO.is_file():
        return 0
    from riftbound_card_db.collection.scan import load_photo
    from riftbound_card_db.vision.ai_detect import AIDetector  # slow import: only when needed

    photo, _ = load_photo(SCAN_PHOTO)
    detections = AIDetector().detect(photo)
    for number, detection in enumerate(detections, 1):
        detection.crop.save(IMG_DIR / f"scan-{number}.jpg", quality=85)
    thumbnail = photo.copy()
    thumbnail.thumbnail((900, 900))
    thumbnail.save(IMG_DIR / "scan-photo.jpg", quality=80)
    return len(detections)


def main() -> None:
    IMG_DIR.mkdir(exist_ok=True)
    try:
        print(f"Copied {copy_card_images()} card image(s).")
        crops = make_scan_crops()
    except PipelineError as e:
        raise SystemExit(f"ERROR: {e.message}\n    fix: {e.fix}") from e
    if crops:
        print(f"Cut {crops} card(s) out of {SCAN_PHOTO.name} for the Review screen.")
    else:
        print(f"No {SCAN_PHOTO} found: the Review screen will show official images instead.")


if __name__ == "__main__":
    main()
