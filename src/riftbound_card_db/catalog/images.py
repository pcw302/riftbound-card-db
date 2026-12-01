"""Download the official card images listed in data/catalog.db into data/images/.

Several card records share one image (e.g. a card and its "(Metal)" printing),
so images are stored once per URL, not once per card. The file name is the last
part of the URL path, which on Riot's CDN is already a content hash, so it is
unique and stable.

Originals are ~780 KB PNGs (744x1039). We only need enough detail to recognise
the card (CLIP looks at 224x224) and to show it in the app, so each image is
saved as a half-size JPEG (~40 KB). Files that already exist are skipped, which
makes re-runs after a new set fast and lets an interrupted download resume.

Each image also gets a small thumbnail (make_thumbnails) for the card grids, which show
up to 96 cards at a time: 23 KB instead of 62 KB on average, which matters because the site
is served from a home upload line. The card page still shows the full image.
"""

import io
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath
from urllib.parse import urlparse

import httpx
from PIL import Image

from riftbound_card_db.errors import PipelineError

MAX_SIZE = (520, 520)  # longest side 520 px: portrait 372x520, landscape 520x372
WORKERS = 8  # parallel downloads; most of the time is spent waiting on the network
# Thumbnails: 260 px on the short side (portrait 260x363). Grid tiles are 96-170 px wide,
# so this is sharp on a 2x phone screen. 2026-12-01, measured on 100 cards: 23 KB on average
# at quality 80, 2.6x smaller than the images. The size is part of the folder name
# (thumbs/260/), so changing it changes every address and browsers can't show a stale one.
THUMB_SHORT_SIDE = 260
THUMB_QUALITY = 80


def thumb_folder(thumbs_dir: Path) -> Path:
    return thumbs_dir / str(THUMB_SHORT_SIDE)


def image_file_name(url: str) -> str:
    """'https://.../0febae...-744x1039.png?accountingTag=RB' -> '0febae...-744x1039.jpg'"""
    return PurePosixPath(urlparse(url).path).stem + ".jpg"


def image_urls(catalog_db: Path) -> list[str]:
    if not catalog_db.is_file():
        raise PipelineError(f"{catalog_db} does not exist.", "Run `uv run riftbound-card-db update` first.")
    con = sqlite3.connect(catalog_db)
    try:
        # Each row is a one-column tuple, so (url,) unpacks it.
        return [url for (url,) in con.execute("SELECT DISTINCT image_url FROM cards ORDER BY image_url")]
    finally:
        con.close()


def download_one(client: httpx.Client, url: str, dest: Path) -> str | None:
    """Download, check and shrink one image. Returns an error message, or None on success."""
    try:
        response = client.get(url)
        response.raise_for_status()
        image: Image.Image = Image.open(io.BytesIO(response.content))
        image.load()  # forces a full decode, so truncated or corrupt files fail here
    except httpx.HTTPStatusError as e:
        return f"{url}: download failed (HTTP {e.response.status_code})"
    except httpx.HTTPError as e:
        return f"{url}: download failed ({e})"
    except OSError as e:  # Pillow raises OSError subclasses for unreadable images
        return f"{url}: not a valid image ({e})"
    image = image.convert("RGB")  # JPEG has no transparency
    image.thumbnail(MAX_SIZE)  # keeps the aspect ratio
    tmp = dest.with_suffix(".tmp")
    image.save(tmp, "JPEG", quality=90)
    tmp.replace(dest)  # only a complete file ever gets the final name
    return None


def download_images(catalog_db: Path, image_dir: Path, client: httpx.Client | None = None) -> int:
    """Download every missing image. Returns how many were downloaded."""
    image_dir.mkdir(parents=True, exist_ok=True)
    # A dict keyed by file name: two URLs that differ only in their query string
    # are the same image and must not be downloaded twice at once into one file.
    by_file = {image_file_name(url): url for url in image_urls(catalog_db)}
    todo: list[tuple[str, Path]] = []  # (url, destination file)
    for name, url in sorted(by_file.items()):
        dest = image_dir / name
        if not dest.is_file():  # skip images downloaded on an earlier run
            todo.append((url, dest))
    if not todo:
        return 0

    if client is None:
        client = httpx.Client(timeout=30, transport=httpx.HTTPTransport(retries=3))
    http_client = client  # a name that is never None, for use inside download()

    def download(job: tuple[str, Path]) -> str | None:
        url, dest = job
        return download_one(http_client, url, dest)

    with http_client, ThreadPoolExecutor(max_workers=WORKERS) as pool:
        # pool.map runs download() on WORKERS threads at once and returns the results in `todo` order.
        results = list(pool.map(download, todo))

    failures = [result for result in results if result is not None]
    if failures:
        shown = "\n  ".join(failures[:10])  # list at most 10, one per line
        if len(failures) > 10:
            more = f"\n  ...and {len(failures) - 10} more"
        else:
            more = ""
        raise PipelineError(
            f"{len(failures)} of {len(todo)} card images could not be downloaded:\n  {shown}{more}",
            "Re-run `uv run riftbound-card-db update`; images already downloaded are kept, so it resumes.",
        )
    return len(todo)


def make_thumbnail(image: Path, dest: Path) -> None:
    with Image.open(image) as opened:
        picture = opened.convert("RGB")
    scale = THUMB_SHORT_SIDE / min(picture.size)
    small = picture.resize((round(picture.width * scale), round(picture.height * scale)), Image.Resampling.LANCZOS)
    tmp = dest.with_suffix(".tmp")
    small.save(tmp, "JPEG", quality=THUMB_QUALITY, optimize=True, progressive=True)
    tmp.replace(dest)  # only a complete file ever gets the final name


def make_thumbnails(image_dir: Path, thumbs_dir: Path) -> int:
    """A thumbnail for every image in image_dir that lacks one. Returns how many were made.
    Existing thumbnails are skipped, so this is quick after the first run."""
    folder = thumb_folder(thumbs_dir)
    folder.mkdir(parents=True, exist_ok=True)
    todo = [image for image in sorted(image_dir.glob("*.jpg")) if not (folder / image.name).is_file()]
    failures = []
    for image in todo:
        try:
            make_thumbnail(image, folder / image.name)
        except OSError as e:  # an unreadable image: name it, after trying the rest
            failures.append(f"{image.name}: {e}")
    if failures:
        raise PipelineError(f"{len(failures)} thumbnail(s) could not be made, e.g. {failures[0]}",
                            f"Delete the damaged image(s) from {image_dir} and run `uv run riftbound-card-db update` again.")
    return len(todo)
