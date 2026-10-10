"""Download the official card images listed in data/catalog.db into data/images/.

Several card records share one image (e.g. a card and its "(Metal)" printing),
so images are stored once per URL, not once per card. The file name is the last
part of the URL path, which on Riot's CDN is already a content hash, so it is
unique and stable.

Originals are ~780 KB PNGs (744x1039). We only need enough detail to recognise
the card (CLIP looks at 224x224) and to show it in the app, so each image is
saved as a half-size JPEG (~40 KB). Files that already exist are skipped, which
makes re-runs after a new set fast and lets an interrupted download resume.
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
